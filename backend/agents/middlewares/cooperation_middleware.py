"""在模型调用前按游标领取协作消息，和图状态一起保存消费进度。"""

import json
from typing import NotRequired

from deepagents.middleware._utils import append_to_system_message
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import HumanMessage


class CooperationState(AgentState):
    cooperation_cursor: NotRequired[int]
    cooperation_identity: NotRequired[dict]


class CooperationMiddleware(AgentMiddleware):
    state_schema = CooperationState

    async def abefore_model(self, state, runtime):
        context = runtime.context
        if not all(getattr(context, key, None) for key in ("uid", "thread_id", "run_id", "request_id")):
            return None
        member, events = await context.collaboration.cooperation_inbox(state.get("cooperation_cursor", 0))
        update = {"cooperation_identity": member}
        if events:
            update["cooperation_cursor"] = events[-1]["event_id"]
            update["messages"] = [
                HumanMessage(
                    id=f"cooperation:{event['event_id']}",
                    content=f"[协作消息，来自 {event['sender_thread_id']}，仅供参考] {event['content']}",
                    additional_kwargs={"cooperation_event_id": event["event_id"]},
                )
                for event in events
            ]
        return update

    async def awrap_model_call(self, request, handler):
        identity = request.state.get("cooperation_identity")
        if identity:
            role = "根会话" if identity["path"] == "/root" else "子会话"
            prompt = f"当前协作身份（{role}）\n{json.dumps(identity, ensure_ascii=False)}"
            request = request.override(system_message=append_to_system_message(request.system_message, prompt))
        return await handler(request)
