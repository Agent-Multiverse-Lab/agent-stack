from abc import abstractmethod
from collections.abc import AsyncGenerator
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.postgres import AsyncPostgresStore
from langgraph.stream.transformers import CustomTransformer
from langgraph.types import Command

from backend.infrastructure.database import postgres_manager
from backend.infrastructure.observability.logger import logger

from .base_context import BaseContext
from .middlewares.tool_lifecycle import ToolEventStream
from .stream_message import AgentCheckpoint, AgentStreamMessage


def build_agent_input_config(
    context: BaseContext,
    *,
    callbacks: list[Any] | None = None,
    metadata: dict[str, Any] | None = None,
    tags: list[str] | None = None,
) -> RunnableConfig:
    """构建仅供 LangChain/LangGraph 单次执行使用的 RunnableConfig。"""

    input_config: RunnableConfig = {
        "configurable": {"thread_id": context.thread_id, "uid": context.uid}
    }
    if callbacks:
        input_config["callbacks"] = list(callbacks)
    if metadata:
        graph_metadata = dict(metadata)
        # run_id 由 LangGraph 标识图执行，业务 Run 单独保留。
        if "run_id" in graph_metadata:
            graph_metadata["s2c_run_id"] = graph_metadata.pop("run_id")
        input_config["metadata"] = graph_metadata
    if tags:
        input_config["tags"] = list(tags)
    return input_config


class BaseAgent:
    name: str = "base_agent"
    description: str = ""
    agent_context: type[BaseContext] = BaseContext
    builtin_tools: tuple[BaseTool, ...] = ()
    model_retry_times: int = 0
    _prepared_tools: tuple[BaseContext, list[BaseTool], set[str]] | None = None

    async def resolve_tools(self, context: BaseContext) -> tuple[list[BaseTool], set[str]]:
        return list(self.builtin_tools), set()

    async def prepare_tools(self, context: BaseContext) -> tuple[list[BaseTool], set[str]]:
        """每个 Run 单独准备，交给同一 Context 构图时消费一次。"""
        tools, mcp_names = await self.resolve_tools(context)
        self._prepared_tools = context, tools, mcp_names
        return tools, mcp_names

    async def tools_for_graph(self, context: BaseContext) -> tuple[list[BaseTool], set[str]]:
        prepared, self._prepared_tools = self._prepared_tools, None
        if prepared is not None and prepared[0] is context:
            return prepared[1], prepared[2]
        return await self.resolve_tools(context)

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

    def stream_messages_with_event(
        self, messages, runtime_context=None, **kwargs,
    ) -> AsyncGenerator[AgentStreamMessage]:
        """以 LangGraph v3 事件流执行新消息。"""
        return self._stream_events({"messages": messages}, runtime_context, **kwargs)

    def stream_message_by_resume(
        self, resume_input: Command, runtime_context=None, **kwargs,
    ) -> AsyncGenerator[AgentStreamMessage]:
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
    ) -> AsyncGenerator[AgentStreamMessage]:
        """统一封装图消息。仅在流正常耗尽后读取一次最终快照。"""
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
        tools = ToolEventStream()
        transformers: list[Any] = list(kwargs.pop("transformers", None) or ())
        if CustomTransformer not in transformers:
            transformers.append(CustomTransformer)
        async with await graph.astream_events(
            input=graph_input,
            config=input_config,
            version="v3",
            transformers=transformers,
            context=context,
            **kwargs,
        ) as stream_events:
            async for event in stream_events:
                if event["method"] in {"tools", "custom"}:
                    event = tools.consume(event)
                    if event is None:
                        continue
                message = AgentStreamMessage.from_event(event)
                if message is not None:
                    yield message

        yield AgentStreamMessage(AgentCheckpoint(await graph.aget_state(input_config)))
