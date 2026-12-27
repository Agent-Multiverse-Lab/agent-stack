"""输入与控制命令的幂等键和意图比较。"""

import hashlib
import json

from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.models.inputs import AgentInputReceipt


def intent_hash(intent: dict) -> str:
    """保留数组顺序，忽略对象字段顺序。回执不保存正文、回答或附件内容。"""
    serialized = json.dumps(intent, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(serialized.encode()).hexdigest()


def require_replay(receipt: AgentInputReceipt, event_type: str, fingerprint: str) -> None:
    if receipt.event_type != event_type or receipt.intent_hash != fingerprint:
        raise AgentRunConflictError("Idempotency-Key 已用于其他输入或控制操作")
