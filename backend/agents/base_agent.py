from abc import abstractmethod
from dataclasses import asdict, is_dataclass
from typing import Any

from langchain_core.messages import ToolMessage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.postgres import AsyncPostgresStore
from langgraph.types import Command

from backend.database import postgres_manager
from backend.utils.logger import logger

from .base_context import BaseContext


def _build_event_input_config(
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


def _json_safe(value: Any) -> Any:
    """把 ProtocolEvent 数据转成可 JSON 序列化的结构，供审计与前端共用。"""
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, dict):
        return {str(key): _json_safe(child) for key, child in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(child) for child in value]
    if hasattr(value, "model_dump"):
        return _json_safe(value.model_dump())
    return str(value)


def _normalize_tool_event_data(data: Any) -> Any:
    """规整 tools 流事件。

    write_todos / task 等返回 Command 的工具，其 tool-finished output 是 Command
    对象，_json_safe 只能退化成 repr 字符串，审计与前端都无法关联结果。这里从
    Command.update["messages"] 取出真正的 ToolMessage，使其与普通工具一致。
    """
    if not isinstance(data, dict) or data.get("event") != "tool-finished":
        return data
    output = data.get("output")
    if not isinstance(output, Command):
        return data
    update = output.update if isinstance(output.update, dict) else {}
    messages = update.get("messages")
    if not isinstance(messages, list):
        return data
    tool_call_id = data.get("tool_call_id")
    tool_message = next(
        (m for m in messages if isinstance(m, ToolMessage) and m.tool_call_id == tool_call_id),
        next((m for m in messages if isinstance(m, ToolMessage)), None),
    )
    if tool_message is None:
        return data
    return {**data, "output": tool_message}


def unpack_data(data: Any) -> Any:
    """拆解Tool输出内容

    Args:
        data (Any): _description_

    Returns:
        Any: _description_
    """
    if data is None or isinstance(data, (str, int, float,bool)):
        return data

    if isinstance(data, dict):
        return {key: unpack_data(value) for key, value in
        data.items()}

    if isinstance(data, (list, tuple, set)):
        return [unpack_data(value) for value in data]

    if is_dataclass(data):
         return unpack_data(asdict(data))

    if hasattr(data, "__dict__"):
        return {
            key: unpack_data(value)
            for key, value in vars(data).items()
            if not key.startswith("_")}

    return data

class BaseAgent:
    name: str = "base_agent"
    description: str = ""
    agent_context: type[BaseContext] = BaseContext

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

    async def stream_messages(
        self, messages: list[str], runtime_context=None, **kwargs
    ):
        """纯异步流失输出之用，测试

        Args:
            messages (list[str]): 输入的对话内容
            runtime_context (_type_, optional): 当前agent执行的上下文

        Yields:
            _type_: _description_
        """

        context: BaseContext = self.agent_context()
        context.update_context(runtime_context or {})
        agent: CompiledStateGraph = await self.get_agent(context)
        async for mode, chunk in agent.astream(
            messages,
            config=runtime_context,
            stream_mode=["messages"],
            **kwargs,
        ):
            if mode == "messages":
                yield mode, chunk[0]
            else:
                yield mode, chunk

    async def stream_messages_with_event(
        self,
        messages: list[str],
        runtime_context=None,
        *,
        callbacks: list[Any] | None = None,
        metadata: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        **kwargs,
    ):
        """使用lanchain 的stream as event 方法输出内容，以便形成可观测的输出模式

        Args:
            messages (list[str]): 输入消息
            runtime_context (_type_, optional): 当前运行所需的上下文， 可能包含agent的仍和配置

        """

        # 配置上下文
        context: BaseContext = self.agent_context()
        context.update_context(runtime_context or {})
        agent: CompiledStateGraph = await self.get_agent(context)
        logger.info(f"智能体：{agent} 初始化成功")

        # 配置运行中的 configuarable 参数， 具体可看 agent 的stream方法
        input_config = _build_event_input_config(
            context,
            callbacks=callbacks,
            metadata=metadata,
            tags=tags,
        )

        # 以 v3 的形式返回，主要是看看效果啥样
        async with await agent.astream_events(
            input={"messages": messages},
            config=input_config,
            version="v3",
            context=context,
            **kwargs,
        ) as stream_events:  # ty:ignore[no-matching-overload]
            async for event in self._stream_agent_events(stream_events, context=context):
                yield event

        yield "agent_checkpoint", await agent.aget_state(input_config)

    async def stream_message_by_resume(
        self,
        resume_input: Command,
        runtime_context=None,
        *,
        callbacks: list[Any] | None = None,
        metadata: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        **kwargs,
    ):
        context: BaseContext = self.agent_context()
        context.update_context(runtime_context or {})
        agent: CompiledStateGraph = await self.get_agent(context)
        logger.info(f"智能体：{agent} Resume 初始化成功")
        input_config = _build_event_input_config(
            context,
            callbacks=callbacks,
            metadata=metadata,
            tags=tags,
        )

        async with await agent.astream_events(
            input=resume_input,
            config=input_config,
            version="v3",
            context=context,
            **kwargs,
        ) as stream_events:
            async for event in self._stream_agent_events(stream_events, context=context):
                yield event

        yield "agent_checkpoint", await agent.aget_state(input_config)

    async def _stream_agent_events(self, stream_events, *, context: BaseContext | None = None):
        """统一转换 LangGraph v3 输出事件。"""
        async for stream_event in stream_events:
            stream_method = stream_event.get("method")
            stream_params = stream_event.get("params") or {}
            stream_data = stream_params.get("data")
            stream_namespace = stream_params.get("namespace", [])
            stream_sequence = stream_event.get("seq")
            stream_timestamp = stream_params.get("timestamp")

            if stream_method == "values":
                logger.info(
                    "当前流式方法=%s | run_id=%s thread_id=%s seq=%s timestamp=%s namespace=%s data=%s",
                    stream_method,
                    context.run_id if context is not None else None,
                    context.thread_id if context is not None else None,
                    stream_sequence,
                    stream_timestamp,
                    stream_namespace,
                    _json_safe(stream_data),
                )
                yield stream_method, stream_data
                continue

            elif stream_method == "messages":
                logger.info(
                    "当前流式方法=%s | run_id=%s thread_id=%s seq=%s timestamp=%s namespace=%s",
                    stream_method,
                    context.run_id if context is not None else None,
                    context.thread_id if context is not None else None,
                    stream_sequence,
                    stream_timestamp,
                    stream_namespace,
                )
                stream_msg, stream_agent_run_metadata = stream_data
                stream_agent_run_metadata = dict(
                    stream_agent_run_metadata or {}
                )
                stream_agent_run_metadata["namespace"] = stream_namespace
                # 审计需要 root StreamMux 的单调 seq 和 wall-clock 毫秒。
                # 协议未提供完整信封时不写审计元数据，避免把不可审计事件当成事实。
                if isinstance(stream_sequence, int) and isinstance(
                    stream_timestamp, int | float
                ):
                    stream_agent_run_metadata["stream_event"] = {
                        "method": stream_method,
                        "namespace": stream_namespace,
                        "seq": stream_sequence,
                        "timestamp": stream_timestamp,
                    }
                yield stream_method, (
                    stream_msg,
                    stream_agent_run_metadata,
                )
                continue

            elif stream_method in ["tools", "tasks"]:
                stream_data = _normalize_tool_event_data(stream_data)
                logger.info(
                    "当前流式方法=%s | run_id=%s thread_id=%s seq=%s timestamp=%s namespace=%s data=%s",
                    stream_method,
                    context.run_id if context is not None else None,
                    context.thread_id if context is not None else None,
                    stream_sequence,
                    stream_timestamp,
                    stream_namespace,
                    _json_safe(stream_data),
                )
                tool_event_payload = {
                    "method": stream_method,
                    "namespace": stream_namespace,
                    "data": _json_safe(stream_data),
                    # 兼容既有前端约定的字段名。
                    "stream_methods": stream_method,
                    "stream_namesapce": stream_namespace,
                    "stream_data": stream_data,
                }
                if isinstance(stream_sequence, int) and isinstance(
                    stream_timestamp, int | float
                ):
                    tool_event_payload["seq"] = stream_sequence
                    tool_event_payload["timestamp"] = stream_timestamp
                yield "agent_execute_event", tool_event_payload
