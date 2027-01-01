"""每次请求按当前授权收窄图已注册的工具，不从模型输入授予能力。"""

from datetime import UTC, datetime

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select

from backend.infrastructure.database import session_context
from backend.infrastructure.database.models import Agent, AgentRun, AgentRunExecution, AgentSession, ApiApplication, AppEndUser, User
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.execution.manifest import fingerprint
from backend.services.agent_service.middlewares.tool_approval import SENSITIVE_TOOLS
from backend.services.agent_service.repositories import AgentSessionRepository
from backend.services.extension_service.mcp.personal import enabled_servers, server_name
from backend.services.extension_service.mcp.service import get_mcp_tools


class ExecutionRevoked(PermissionError):
    """身份或租约失效，整个执行应终止。"""


async def require_execution(context: BaseContext) -> dict:
    """复核实际执行、会话树、角色和调用账号。返回的配置只用于收紧权限。"""
    from backend.services.agent_service.buildin import AGENT_CLASSES

    if not all((context.uid, context.thread_id, context.request_id, context.run_id, context.worker_id, context.agent_slug)):
        raise ExecutionRevoked("缺少有效的执行身份")
    now = datetime.now(UTC)
    visible = AgentSessionRepository.accessible_sessions(context.uid).with_only_columns(AgentSession.id)
    async with session_context() as db:
        row = (await db.execute(
            select(Agent, AgentSession.tree_root_thread_id, User.is_active, User.is_app_user)
            .select_from(AgentRun)
            .join(AgentRunExecution, AgentRunExecution.run_id == AgentRun.id)
            .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
            .join(Agent, Agent.slug == AgentRun.agent_id)
            .join(User, User.uid == AgentRun.uid)
            .where(
                AgentRun.id == context.run_id, AgentRun.uid == context.uid, AgentRun.thread_id == context.thread_id,
                AgentRun.request_id == context.request_id, AgentRun.agent_id == context.agent_slug,
                AgentRun.worker_id == context.worker_id, AgentRun.agent_status == "running", AgentRun.lease_expires_at > now,
                AgentRunExecution.worker_id == context.worker_id, AgentRunExecution.status == "running",
                AgentRunExecution.finished_at.is_(None), AgentRunExecution.lease_expires_at > now,
                AgentSession.id.in_(visible), AgentSession.thread_id == context.thread_id, AgentSession.agent_id == Agent.slug,
                AgentSession.cooperation_stopped.is_(False), AgentSession.workdir_path == context.workdir_path,
                Agent.enabled.is_(True),
            )
        )).one_or_none()
        if row is None:
            raise ExecutionRevoked("当前执行已停止或失去访问权限")
        agent, root, active, app_user = row
        backend = AGENT_CLASSES.get(agent.backend_id)
        if not backend or type(context) is not backend.agent_context or (agent.internal_only and (not root or root == context.thread_id)):
            raise ExecutionRevoked("智能体使用权限已变更")
        # 应用终端身份没有本地登录权限，按所属应用的根会话和所有者复查。
        if app_user:
            if active or not await db.scalar(
                select(ApiApplication.id).join(AppEndUser, AppEndUser.app_id == ApiApplication.id)
                .join(User, User.uid == ApiApplication.owner_uid)
                .join(AgentSession, AgentSession.agent_id == ApiApplication.agent_id)
                .where(
                    AppEndUser.uid == context.uid, AppEndUser.enabled.is_(True), ApiApplication.enabled.is_(True),
                    User.is_active.is_(True), User.is_app_user.is_(False), AgentSession.uid == context.uid,
                    AgentSession.thread_id == (root or context.thread_id),
                )
            ):
                raise ExecutionRevoked("应用调用权限已失效")
        elif not active:
            raise ExecutionRevoked("执行账号已停用")
        return agent.agent_config or {}


def _skill_path_allowed(runtime, name, args):
    if name not in {"read_file", "ls", "glob", "grep"}:
        return True
    path = args.get("file_path" if name == "read_file" else "path") or "/"
    if not isinstance(path, str) or ".." in path.split("/"):
        return False
    # 全局搜索会跨过组合后端的路由边界，限定到一个明确的目录。
    if name in {"glob", "grep"} and path in {"/", "."}:
        return False
    if path != "/skill" and not path.startswith("/skill/"):
        return True
    slug = path.removeprefix("/skill").lstrip("/").partition("/")[0]
    return runtime is not None and any(skill.slug == slug for skill in runtime.current())


def _skill_binding(context, source_id, call, activation):
    """绑定当前声明及其读取记录。检查点只额外保存摘要。"""
    skills = context.skill_runtime
    return fingerprint({
        "owner": [context.uid, context.thread_id, context.agent_slug],
        "message": source_id, "call": [call["id"], call["name"], call["args"]],
        "activation": activation, "skills": skills.snapshot(),
        "tools": sorted(skills.gated_tools), "mcps": sorted(skills.gated_mcps),
    })


class AuthorizationMiddleware(AgentMiddleware):
    """注册表来自实际图构造。工具节点绕过模型的直接输入同样校验。"""

    def __init__(self, tools, middleware):
        self._registered = {}
        provided = [tool for item in middleware for tool in getattr(item, "tools", ())]
        self._middleware_tools = {tool.name for tool in provided}
        for tool in [*tools, *provided]:
            if tool.name in self._registered:
                raise ValueError(f"工具名称冲突：{tool.name}")
            self._registered[tool.name] = tool
        self._servers = {
            name: server for name, tool in self._registered.items()
            if (server := (getattr(tool, "metadata", None) or {}).get("mcp_server"))
        }

    async def _allowed(self, context, state):
        current = await require_execution(context)
        role_tools, role_mcps = current.get("tools"), current.get("mcps")
        skill_filter = context.skill_runtime.tool_filter(state) if context.skill_runtime else None
        shared, personal = {}, set()
        if self._servers:
            shared = {tool.name: (tool.metadata or {}).get("mcp_server") for tool in await get_mcp_tools(context.mcps)}
            if not context.mcps and not role_mcps:
                async with session_context() as db:
                    personal = {server_name(row.slug) for row in await enabled_servers(db, context.uid)}

        def allowed(name):
            if name in self._middleware_tools:
                return True
            server = self._servers.get(name)
            if server:
                if role_mcps and server not in role_mcps or context.mcps and server not in context.mcps:
                    return False
                if shared.get(name) != server and server not in personal:
                    return False
            elif context.tools and name not in context.tools or role_tools and name not in role_tools:
                return False
            return skill_filter is None or skill_filter(name, server)

        return {name for name in self._registered if allowed(name)}

    async def awrap_model_call(self, request, handler):
        allowed = await self._allowed(request.runtime.context, request.state)
        tools = [tool for tool in request.tools if tool.name in allowed and self._registered[tool.name] is tool]
        return await handler(request.override(tools=tools))

    async def aafter_model(self, state, runtime):
        """推理期间可能撤权，工具审批和最终回答前再检查一次。"""
        context = runtime.context
        await require_execution(context)
        skills = context.skill_runtime
        activation = state.get("activated_skills", {})
        messages = state.get("messages", [])
        source = messages[-1] if messages else None
        pending = {}
        if skills and activation.get("scope") == skills.scope and isinstance(source, AIMessage) and source.id:
            for call in source.tool_calls:
                name = call["name"]
                if name in SENSITIVE_TOOLS and (name in skills.gated_tools or name == "call_image_mcp" and skills.gated_mcps):
                    pending[call["id"]] = _skill_binding(context, source.id, call, activation)
        if pending or state.get("pending_skill_calls"):
            return {"pending_skill_calls": pending}
        return None

    async def awrap_tool_call(self, request, handler):
        context = request.runtime.context
        call = request.tool_call
        state = request.state
        binding = state.get("pending_skill_calls", {}).get(call["id"])
        skills = context.skill_runtime
        activation = state.get("activated_skills", {})
        # 审批后图直接进入工具节点。只给原声明临时使用旧读取记录，不写回新 Run。
        if binding and (not skills or activation.get("scope") != skills.scope):
            source = next((m for m in reversed(state["messages"]) if isinstance(m, AIMessage)), None)
            if not skills or not source or binding != _skill_binding(context, source.id, call, activation):
                await require_execution(context)
                return ToolMessage(content="技能授权或工具声明已变更，请重新发起调用。", tool_call_id=call["id"], name=call["name"], status="error")
            state = {**state, "activated_skills": {**activation, "scope": skills.scope}}
        allowed = await self._allowed(context, state)
        name, args = call["name"], call["args"]
        target = args.get("tool_name") if name == "call_image_mcp" else None
        if (
            name not in allowed or self._registered[name] is not request.tool
            or not _skill_path_allowed(context.skill_runtime, name, args)
            or name == "call_image_mcp" and (not isinstance(target, str) or target not in self._servers or target not in allowed)
        ):
            return ToolMessage(content="当前执行无权使用该工具或资源。", tool_call_id=call["id"], name=name, status="error")
        return await handler(request)
