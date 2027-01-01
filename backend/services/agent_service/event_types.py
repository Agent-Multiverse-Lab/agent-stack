"""Agent 会话的客户端命令、图内事件和对外发布的事件。"""

from enum import StrEnum


class AgentSessionCommandType(StrEnum):
    MESSAGE = "agent.session.input.message"
    RESUME = "agent.session.input.resume"
    CANCEL = "agent.session.input.cancel"
    CONTINUE = "agent.session.input.continue"
    PROMOTE = "agent.session.input.promote"
    CANCEL_INPUT = "agent.session.input.cancel_input"
    TREE_STOP = "agent.session.tree.stop"
    TREE_CONTINUE = "agent.session.tree.continue"


class AgentSessionEventType(StrEnum):
    MODEL_STARTED = "agent.session.turn.model.started"
    OUTPUT_TEXT_DELTA = "agent.session.turn.output_text.delta"
    REASONING_DELTA = "agent.session.turn.reasoning.delta"
    CONTENT_BLOCK_DONE = "agent.session.turn.content_block.done"
    TOOL_CALL_ADDED = "agent.session.turn.tool_call.added"
    MODEL_COMPLETED = "agent.session.turn.model.completed"
    TOOL_STARTED = "agent.session.turn.tool.started"
    TOOL_OUTPUT_DELTA = "agent.session.turn.tool.output.delta"
    TOOL_FINISHED = "agent.session.turn.tool.finished"
    TOOL_RESULT = "agent.session.turn.tool.result"
    TOOL_ERROR = "agent.session.turn.tool.error"
    STATE_UPDATED = "agent.session.state.updated"
    TASK_UPDATED = "agent.session.turn.task.updated"
    COMPRESSION_STARTED = "agent.session.turn.context_compression.started"
    COMPRESSION_COMPLETED = "agent.session.turn.context_compression.completed"
    COMPRESSION_FAILED = "agent.session.turn.context_compression.failed"
    CHECKPOINT = "agent.session.turn.checkpoint"

    STARTED = "agent.session.turn.started"
    OUTPUT_TEXT_SNAPSHOT = "agent.session.turn.output_text.snapshot"
    INTERACTION_REQUIRED = "agent.session.turn.interaction.required"
    WAITING = "agent.session.turn.waiting"
    COMPLETED = "agent.session.turn.completed"
    FAILED = "agent.session.turn.failed"
    CANCELLED = "agent.session.turn.cancelled"
    INTERRUPTED = "agent.session.turn.interrupted"
    YIELDED = "agent.session.turn.yielded"


TERMINAL_EVENTS = {
    "completed": AgentSessionEventType.COMPLETED,
    "failed": AgentSessionEventType.FAILED,
    "cancelled": AgentSessionEventType.CANCELLED,
    "interrupted": AgentSessionEventType.INTERRUPTED,
    "yielded": AgentSessionEventType.YIELDED,
}

DELTA_EVENTS = frozenset({AgentSessionEventType.OUTPUT_TEXT_DELTA, AgentSessionEventType.REASONING_DELTA})
COMPRESSION_EVENTS = frozenset(
    {
        AgentSessionEventType.COMPRESSION_STARTED,
        AgentSessionEventType.COMPRESSION_COMPLETED,
        AgentSessionEventType.COMPRESSION_FAILED,
    }
)

# 普通会话更新可以直接投递。交互和终态由 Worker 在结算后单独发布。
STREAM_UPDATES = frozenset(
    {
        *DELTA_EVENTS,
        *COMPRESSION_EVENTS,
        AgentSessionEventType.TOOL_CALL_ADDED,
        AgentSessionEventType.TOOL_STARTED,
        AgentSessionEventType.TOOL_OUTPUT_DELTA,
        AgentSessionEventType.TOOL_FINISHED,
        AgentSessionEventType.TOOL_RESULT,
        AgentSessionEventType.TOOL_ERROR,
        AgentSessionEventType.STATE_UPDATED,
        AgentSessionEventType.TASK_UPDATED,
    }
)
