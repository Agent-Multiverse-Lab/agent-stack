"""对模型提出的敏感调用，在进入工具节点之前集中确认。"""

import json
from hashlib import sha256
from typing import Any

from langchain.agents.middleware import HumanInTheLoopMiddleware

from backend.workspace.filesystem import normalize_workspace_path

SENSITIVE_TOOLS = ("execute", "write_file", "edit_file")


def create_tool_approval_middleware(context) -> HumanInTheLoopMiddleware:
    """保留相同的图拓扑。只有本次输入显式选择信任才可跳过审批。"""
    trusted = getattr(context, "tool_approval_mode", None) == "always_trust"
    has_project = bool(getattr(context, "workdir_path", None))

    def requires_approval(request) -> bool:
        if trusted:
            return False
        if request.tool_call["name"] == "execute" or not has_project:
            return True
        args = request.tool_call.get("args")
        path = args.get("file_path") if isinstance(args, dict) else None
        if not isinstance(path, str) or not path.startswith("/workspace/"):
            return True
        try:
            return normalize_workspace_path(path) != path
        except ValueError:
            return True

    return HumanInTheLoopMiddleware(interrupt_on={
        name: {"allowed_decisions": ["approve", "reject"], "when": requires_approval}
        for name in SENSITIVE_TOOLS
    })


def approval_questions(payload: dict) -> list[dict]:
    """只显示原始调用，问题 ID 绑定参数和顺序。避免客户端重新序列化大整数。"""
    actions = payload["action_requests"]
    if not isinstance(actions, list) or not actions:
        raise ValueError("工具审批缺少待确认操作")
    questions = []
    for index, action in enumerate(actions):
        if not isinstance(action, dict) or action.get("name") not in SENSITIVE_TOOLS or not isinstance(action.get("args"), dict):
            raise ValueError("工具审批操作无效")
        name = action["name"]
        args = json.dumps(action["args"], ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        digest = sha256(f"{name}\n{args}".encode()).hexdigest()
        questions.append({
            "question_id": f"approval_{index}_{digest}",
            "question": args,
            "tool_name": name,
            "options": [{"label": "批准", "value": "approve"}, {"label": "拒绝", "value": "reject"}],
        })
    return questions


def resume_decisions(pending, answers: dict) -> dict[str, Any]:
    """从当前 checkpoint 重建审批顺序，不接受替换参数、修改调用或自动补全。"""
    payload = getattr(pending, "value", None)
    if not isinstance(payload, dict) or "action_requests" not in payload:
        return answers
    ids = [question["question_id"] for question in approval_questions(payload)]
    if set(answers) != set(ids) or any(value not in ("approve", "reject") for value in answers.values()):
        raise ValueError("工具审批与当前等待操作不一致")
    return {"decisions": [{"type": answers[key]} for key in ids]}
