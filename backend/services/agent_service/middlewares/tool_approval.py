"""对模型提出的敏感调用，在进入工具节点之前集中确认。"""

import json
from hashlib import sha256
from typing import Any

from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.messages import AIMessage

from backend.services.model_service.image_models import IMAGE_MODELS
from backend.services.workspace_service.filesystem import normalize_workspace_path

IMAGE_TOOLS = ("generate_image", "edit_image")
SENSITIVE_TOOLS = ("execute", "write_file", "edit_file", "call_image_mcp", *IMAGE_TOOLS)


def _image_target(value: str | None) -> str:
    """仅向审批界面暴露内置供应商和模型，不透传无效配置。"""
    if not isinstance(value, str):
        return ""
    provider, _, model = value.partition(":")
    return value if model in IMAGE_MODELS.get(provider, ()) else ""


def create_tool_approval_middleware(context) -> HumanInTheLoopMiddleware:
    """保留相同的图拓扑。只有本次输入显式选择信任才可跳过审批。"""
    trusted = getattr(context, "tool_approval_mode", None) == "always_trust"
    has_project = bool(getattr(context, "workdir_path", None))

    def requires_approval(request) -> bool:
        if trusted:
            return False
        if request.tool_call["name"] in ("execute", "call_image_mcp", *IMAGE_TOOLS) or not has_project:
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
        name: {
            "allowed_decisions": ["approve", "reject"], "when": requires_approval,
            **({"description": _image_target(getattr(context, "image_model", None))} if name in IMAGE_TOOLS else {}),
        }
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
        details = action["args"]
        if name in IMAGE_TOOLS:
            details = {"image_model": _image_target(action.get("description")), "arguments": details}
        args = json.dumps(details, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        digest = sha256(f"{name}\n{args}".encode()).hexdigest()
        questions.append({
            "question_id": f"approval_{index}_{digest}",
            "question": args,
            "tool_name": name,
            "options": [{"label": "批准", "value": "approve"}, {"label": "拒绝", "value": "reject"}],
        })
    return questions


def resume_decisions(pending, answers: dict, *, image_model: str | None = None) -> dict[str, Any]:
    """从当前 checkpoint 重建审批顺序，不接受替换参数、修改调用或自动补全。"""
    payload = getattr(pending, "value", None)
    if not isinstance(payload, dict) or "action_requests" not in payload:
        return answers
    ids = [question["question_id"] for question in approval_questions(payload)]
    if set(answers) != set(ids) or any(value not in ("approve", "reject") for value in answers.values()):
        raise ValueError("工具审批与当前等待操作不一致")
    for key, action in zip(ids, payload["action_requests"], strict=True):
        if action["name"] in IMAGE_TOOLS and answers[key] == "approve":
            target = _image_target(action.get("description"))
            if not target or target != _image_target(image_model):
                raise ValueError("图片模型不可用或已变更，请重新发起图片请求")
    return {"decisions": [{"type": answers[key]} for key in ids]}


def rejected_tool_calls(pending, resume: dict, checkpoint) -> set[tuple[str, str]]:
    """按等待点的参数和顺序绑定拒绝项，调用编号只取自对应的模型声明。"""
    payload = getattr(pending, "value", None)
    if not isinstance(payload, dict) or "action_requests" not in payload:
        return set()
    decisions = resume["decisions"]
    if not any(item["type"] == "reject" for item in decisions):
        return set()

    messages = checkpoint.values["messages"]
    source = messages[-1] if messages else None
    if not isinstance(source, AIMessage) or not source.id:
        raise ValueError("审批等待点缺少来源模型消息")
    calls = iter(source.tool_calls)
    rejected = set()
    for action, decision in zip(payload["action_requests"], decisions, strict=True):
        # 同批可能有免审批的工具和多次同名同参调用。每个声明最多消费一次。
        call = next((c for c in calls if c["name"] == action["name"] and c["args"] == action["args"]), None)
        if not call or not call.get("id"):
            raise ValueError("待审批操作与当前模型的工具声明不一致")
        if decision["type"] == "reject":
            rejected.add((source.id, call["id"]))
    return rejected
