from abc import abstractmethod
from collections.abc import AsyncIterator
from typing import Any, Literal, NamedTuple

from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.postgres import AsyncPostgresStore
from langgraph.stream import ProtocolEvent
from langgraph.types import Command, StateSnapshot

from backend.database import postgres_manager
from backend.utils.logger import logger

from .base_context import BaseContext


class AgentStreamEnd(NamedTuple):
    """本次图执行结束时的快照，兼容现有的 (method, payload) 解包。"""

    method: Literal["agent_checkpoint"]
    checkpoint: StateSnapshot


def build_agent_input_config(
    context: BaseContext,
    *,
    callbacks: list[Any] | None = None,
    metadata: dict[str, Any] | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """构建仅供 LangChain/LangGraph 单次执行使用的 RunnableConfig。"""

    input_config: dict[str, Any] = {
        "configurable": {"thread_id": context.thread_id, "uid": context.uid}
    }
    if callbacks:
        input_config["callbacks"] = list(callbacks)
    if metadata:
        input_config["metadata"] = dict(metadata)
    if tags:
        input_config["tags"] = list(tags)
    return input_config


class BaseAgent:
    name: str = "base_agent"
    description: str = ""
    agent_context: type[BaseContext] = BaseContext
    builtin_tools: tuple[BaseTool, ...] = ()

    def get_store(self) -> AsyncPostgresStore:
        '''获取当前进程已初始化的 LangGraph Store。'''

        return postgres_manager.get_langgraph_store()

    def get_checkpointer(self) -> AsyncPostgresSaver:
        '''获取当前进程已初始化的 LangGraph Checkpointer。'''

        return postgres_manager.get_langgraph_checkpointer()

    @property
    def module_name(self):
        return self.__class__.__name__

    def id(self):
        return f"{self.module_name}_{self.name}"

    @abstractmethod
    async def get_agent(self, context: BaseContext) -> CompiledStateGraph:
        pass

    @abstractmethod
    async def _build_agent(
        self, context: Any, /, *, tools: list[BaseTool], chat_model: BaseChatModel,
    ) -> CompiledStateGraph:
        """允许清理等待点时复用原图结构并注入禁用推理的模型。"""
        raise NotImplementedError

    def _resolve_context(self, runtime_context: BaseContext | dict | None) -> BaseContext:
        if isinstance(runtime_context, self.agent_context):
            return runtime_context
        if runtime_context is not None and not isinstance(runtime_context, dict):
            raise TypeError(f"runtime_context 必须是 {self.agent_context.__name__} 或字典")
        context = self.agent_context()
        if runtime_context:
            context.update_context(runtime_context)
        return context

    async def stream_messages(self, messages: list[str], runtime_context=None, **kwargs):
        """原样返回 messages 模式的 (mode, (message, metadata))。"""
        context = self._resolve_context(runtime_context)
        config = build_agent_input_config(context)
        if isinstance(runtime_context, dict):
            # 旧入口同时接受 RunnableConfig，保留调用方选中的 checkpoint 和跟踪选项。
            configurable = {**config["configurable"], **(runtime_context.get("configurable") or {})}
            context.thread_id = configurable["thread_id"]
            context.uid = configurable["uid"]
            config = {**runtime_context, "configurable": configurable}
        graph = await self.get_agent(context)
        async for item in graph.astream(
            {"messages": messages},
            config=config,
            context=context,
            stream_mode=["messages"],
            **kwargs,
        ):
            yield item

    def stream_messages_with_event(self, messages, runtime_context=None, **kwargs):
        """以 LangGraph v3 事件流执行新消息。"""
        return self._stream_events({"messages": messages}, runtime_context, **kwargs)

    def stream_message_by_resume(self, resume_input: Command, runtime_context=None, **kwargs):
        """从现有 checkpoint 恢复，并返回相同的事件协议。"""
        return self._stream_events(resume_input, runtime_context, **kwargs)

    async def _stream_events(
        self,
        graph_input,
        runtime_context: BaseContext | dict | None,
        *,
        graph: CompiledStateGraph | None = None,
        callbacks: list[Any] | None = None,
        metadata: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        **kwargs,
    ) -> AsyncIterator[ProtocolEvent | AgentStreamEnd]:
        """透传图事件。仅在流正常耗尽后读取一次最终快照。"""
        context = self._resolve_context(runtime_context)
        if graph is None:
            graph = await self.get_agent(context)
        logger.info("开始 Agent 事件流：run_id=%s thread_id=%s", context.run_id, context.thread_id)
        input_config = build_agent_input_config(
            context,
            callbacks=callbacks,
            metadata=metadata,
            tags=tags,
        )
        async with await graph.astream_events(
            input=graph_input,
            config=input_config,
            version="v3",
            context=context,
            **kwargs,
        ) as stream_events:  # ty:ignore[no-matching-overload]
            async for event in stream_events:
                yield event

        yield AgentStreamEnd("agent_checkpoint", await graph.aget_state(input_config))
