# Agent 会话 API

状态：implemented
类型：architecture
Owner：Agent、会话 API 与聊天页

## 问题

聊天页原先分别按会话、请求、轮次和执行段拼接地址。恢复对话时，页面需要判断该向哪个入口发命令，服务端也要在多个路由重复校验资源归属。首次创建会话的响应丢失后，重试还会多建一个会话。

## 决策

- [管理接口](../../../../backend/api/router/agents/management.py)使用 `/api/agent`。聊天页在 `/api/v1/agents/` 读取可用 Agent，通过 [会话路由组](../../../../backend/api/router/controller_v1/agents/__init__.py) 访问会话与文件。项目、技能、工具和定时任务各自挂载在 `/api/projects`、`/api/skills`、`/api/system/tools` 和 `/api/scheduled-tasks`。
- `POST /api/v1/agents/sessions` 在用户锁内校验创建意图，返回 201。响应中的 `thread_id` 用作后续请求的 `session_id`。列表和搜索分别读集合与 `/search`，更新和归档分别向会话本身与 `/archive` 发起 POST。
- [前端事件客户端](../../../../frontend/src/api/agent-session.ts)每次向会话下的 `POST /events` 投递一个事件。消息、人工回答、取消执行、继续队列、转向和取消排队共用入口。创建会话和投递事件均要求 `Idempotency-Key`，每个操作使用新键，重试复用原键。同键改写内容返回 409。
- 接收事件返回 202，可按 `GET /receipt?idempotency_key=…` 查询标识。通过 `GET /events` 订阅会话，重连时发送 `Last-Event-ID`（执行段 ID 与 Redis 偏移量，以冒号分隔）。收到 `agent.session.resync` 时重新读取会话。只跟踪某次派发或执行时使用 `input_id` 或 `run_id` 过滤。
- [请求级控制器](../../../../backend/api/router/controller_v1/agents/controllers.py)复用认证用户与数据库会话，校验输入和执行段归属。子会话的人工回答仍需验证根会话、目标轮次和等待点。订阅开始前释放请求占用的数据库连接。

## 替代方案

同时保留原有路由可以分批升级客户端，但会长期维护两套命令校验和重放约定。把管理接口与聊天目录合并则需要额外区分已停用与允许发起对话的 Agent。

## 后果

前后端须同步升级。旧的聊天、文件库、按执行段直接写入的地址已移除。已有会话与执行记录沿用原表，本次路由调整无需新增迁移。HTTP 202 表示命令已受理，最终结果通过事件或轮次详情读取。

## 验证

[路由契约](../../../../test/integration/agent/test_agent_session_api.py)校验方法、状态码与必填头。[并发派发测试](../../../../test/integration/services/test_agent_run_request_dispatch.py)使用独立 PostgreSQL schema 验证重复建会话、重复输入和跨会话访问。[聊天页接口测试](../../../../frontend/src/api/agent-run.test.ts)验证客户端发出的事件。
