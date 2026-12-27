"""实时事件和会话恢复共用的人工等待点格式。"""

from typing import Any

from backend.services.agent_service.execution.interrupts import AskHumanPayload, parse_interrupt_questions
from backend.services.agent_service.middlewares.tool_approval import approval_questions


def _build_ask_human_interrupt(
    interrupt_payload: dict[str, Any], *, thread_id: str, run_id: str
) -> AskHumanPayload:
    """构建关联会话与来源 Run 的提问载荷。"""

    questions = parse_interrupt_questions(interrupt_payload.get("questions", []))

    if not questions:
        questions = [
            {
                "question_id": "continue_confirmation",
                "question": "接下来是否继续？",
                "options": [
                    {"label": "继续", "value": "continue"},
                    {"label": "暂不继续", "value": "pause"},
                ],
            }
        ]

    return AskHumanPayload(
        thread_id=thread_id,
        run_id=run_id,
        questions=questions,
        name=interrupt_payload.get("name", "ask_user"),
    )


def _format_interrupt_payload(interrupt_value: Any) -> dict[str, Any]:
    """读取持久化的提问或 LangGraph 提供的中断对象。"""
    if isinstance(interrupt_value, dict):
        return interrupt_value
    payload = getattr(interrupt_value, "value", None)
    return payload if isinstance(payload, dict) else {"questions": getattr(interrupt_value, "questions", [])}


def build_agent_interrupt_message(
    interrupt_value: Any, *, thread_id: str, run_id: str
) -> dict[str, Any]:
    """将 AskHuman 实体转换为事件和线程详情使用的字典。"""
    interrupt_payload = _format_interrupt_payload(interrupt_value)
    if "action_requests" in interrupt_payload:
        interrupt_payload = {"name": "tool_approval", "questions": approval_questions(interrupt_payload)}
    ask_human = _build_ask_human_interrupt(
        interrupt_payload, thread_id=thread_id, run_id=run_id
    )
    return {"status": "ask_human", **ask_human.to_dict()}
