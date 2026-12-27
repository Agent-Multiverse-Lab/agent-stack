"""会话历史、按轮查询和最终回答共享消息、工具和附件投影。"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database import AgentRun, AgentSession, Attachment, Message, MessageAttachment
from backend.infrastructure.storage import get_storage
from backend.infrastructure.storage.minio import ATTACHMENT_BUCKET_NAME
from backend.services.agent_service.repositories import AgentMessageRepository, AgentRunRepository, AgentTurnRepository, MessageAttachmentRepository
from backend.services.agent_service.repositories.answer_feedback import page_feedback
from backend.services.agent_service.sessions.public_resources import public_run, run_response


def model_usage(message: Message) -> dict[str, int] | None:
    """仅投影已完成调用的可靠计数，保留真实零值并排除布尔值。"""
    usage = message.usage
    if not message.operation_id or message.execution_status != "completed" or not isinstance(usage, dict):
        return None
    keys = ("input_tokens", "output_tokens", "total_tokens")
    if any(type(usage.get(key)) is not int or usage[key] < 0 for key in keys):
        return None
    result = {key: usage[key] for key in keys}
    for side, key in (("input", "cache_read"), ("output", "reasoning")):
        details = usage.get(f"{side}_token_details")
        value = details.get(key) if isinstance(details, dict) else None
        if type(value) is int and 0 <= value <= result[f"{side}_tokens"]:
            result[f"{key}_tokens"] = value
    return result


async def list_session_items(
    db: AsyncSession, agent_session: AgentSession, *, message_limit: int,
    before_message_id: int | None = None, turn_id: str | None = None, public: bool = True,
) -> dict:
    """历史页按显示顺序返回，下一页游标指向本页最早一条消息。"""
    message_repo = AgentMessageRepository(db)
    messages_desc = await message_repo.list_messages(
        agent_session_id=int(agent_session.id),
        turn_id=turn_id,
        limit=message_limit + 1,
        before_message_id=before_message_id,
    )
    has_more = len(messages_desc) > message_limit
    page_desc = messages_desc[:message_limit]
    next_before_message_id = int(page_desc[-1].id) if has_more and page_desc else None
    return {
        "messages": list(reversed(await serialize_messages(db, agent_session, page_desc, public=public))),
        "next_before_message_id": next_before_message_id,
    }


async def serialize_messages(db: AsyncSession, agent_session: AgentSession, messages: list[Message], *, public: bool = False) -> list[dict]:
    """批量读取页内 Run 与附件，跨页去除重复的工具记录。"""
    if not messages:
        return []
    message_repo = AgentMessageRepository(db)
    run_ids = list(
        {
            str(message.agent_run_id)
            for message in messages
            if message.agent_run_id is not None
        }
    )
    run_repository = AgentRunRepository(db)
    runs = await run_repository.get_agent_session_runs(
        run_ids=run_ids,
        agent_session_id=int(agent_session.id),
    )
    model_ids = set()
    if any(message.message_type == "model_audit" or getattr(message, "operation_id", None) for message in messages):
        model_ids = await AgentTurnRepository(db).list_model_operation_ids(
            agent_session_id=int(agent_session.id), run_ids=list(runs),
        )
    feedback = await page_feedback(db, agent_session, [
        message.id for message in messages
        if (run := runs.get(str(message.agent_run_id))) and getattr(run, "output_message_id", None) == message.id
    ])
    attachment_rows = await MessageAttachmentRepository(
        db
    ).list_attachments_by_message_ids([int(message.id) for message in messages])
    message_attachments = await _message_attachment_payloads(attachment_rows)
    audited_tool_ids = await message_repo.list_tool_audit_ids(
        agent_session_id=int(agent_session.id),
    )
    project_run = public_run if public else run_response
    return [
        {
            "message_id": int(message.id),
            "can_rate": message.id in feedback,
            "feedback": feedback.get(message.id),
            "role": str(message.role),
            "content": str(message.content),
            **_message_process_response(message, audited_tool_ids, runs.get(str(message.agent_run_id))),
            "image_content": (
                str(message.image_content)
                if message.image_content is not None
                else None
            ),
            "message_type": str(message.message_type or "text"),
            "status": str(message.status),
            "request_id": (
                str(message.request_id)
                if message.request_id is not None
                else None
            ),
            "run": project_run(
                runs.get(str(message.agent_run_id))
                if message.agent_run_id is not None
                else None
            ),
            "attachments": message_attachments.get(int(message.id), []),
            "sequence": message.sequence,
            "started_at": message.started_at,
            "finished_at": message.finished_at,
            "duration_ms": message.duration_ms,
            "execution_status": message.execution_status,
            "is_model_operation": message.id in model_ids,
            "usage": model_usage(message) if message.id in model_ids else None,
            "created_at": message.created_at,
            "updated_at": message.updated_at,
        }
        for message in messages
    ]


def _message_process_response(
    message: Message, audited_tool_ids: set[str], run: AgentRun | None = None,
) -> dict[str, Any]:
    metadata = message.msg_metadata or {}
    tool_calls = []
    if message.message_type == "tool_audit":
        tool_calls.append({
            "tool_call_id": metadata["tool_call_id"],
            "name": metadata["tool_name"],
            "args": metadata.get("input", {}),
            "status": (
                "cancelled" if message.execution_status == "interrupted" and run is not None
                and run.agent_status == "cancelled" else
                {"failed": "error", "abandoned": "stopped"}.get(
                    message.execution_status, message.execution_status,
                )
            ),
            "output": metadata.get("output", message.content),
            "error": metadata.get("error_message"),
        })
    else:
        for tool in message.tool_calls:
            if tool.tool_call_id in audited_tool_ids:
                continue
            tool_calls.append({
                "tool_call_id": tool.tool_call_id,
                "name": tool.tool_name,
                "args": tool.tool_arguments,
                "status": "completed" if tool.status == "success" else (tool.status or "pending"),
                "output": tool.tool_result,
                "error": tool.tool_result if tool.status == "error" else None,
            })
    return {
        "reasoning_content": metadata.get("reasoning_content", ""),
        "tool_calls": tool_calls,
        "agent_state": metadata.get("agent_state"),
    }


async def _message_attachment_payloads(
    rows: list[tuple[MessageAttachment, Attachment]],
) -> dict[int, list[dict[str, Any]]]:
    """按消息分组并生成可用附件的短时访问 URL。"""
    storage = get_storage()
    access_urls: dict[int, str] = {}
    grouped: dict[int, list[dict[str, Any]]] = {}
    for link, attachment in rows:
        attachment_id = int(attachment.id)
        available = attachment.deleted_at is None
        access_url = None
        if available:
            access_url = access_urls.get(attachment_id)
            if access_url is None:
                access_url = await storage.create_file_access_url(
                    ATTACHMENT_BUCKET_NAME,
                    str(attachment.object_name),
                )
                access_urls[attachment_id] = access_url

        grouped.setdefault(int(link.message_id), []).append(
            {
                "file_id": str(attachment.file_id),
                "file_name": str(attachment.file_name),
                "content_type": str(attachment.content_type),
                "file_size": int(attachment.file_size),
                "available": available,
                "access_url": access_url,
            }
        )
    return grouped
