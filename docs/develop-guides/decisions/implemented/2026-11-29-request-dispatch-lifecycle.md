# Agent Run 请求分发与等待队列生命周期收敛

状态：implemented
类型：architecture
Owner：请求与队列 Service/Repository、AgentRunRequest Schema、Worker 恢复巡检、Steer 中间件与前端等待区

## 问题

请求等待区需要保证会话串行执行与故障可恢复，但旧实现存在四类语义缺口：

1. 空闲会话提交新请求只校验活跃 Run，忽略非空等待区，导致新请求插队并破坏 `reject` 语义；
2. 派发时冻结模型停用导致事务整体回滚，毒丸请求滞留队头阻塞后续请求；
3. `steer` 缺少同会话单条约束与目标 Run 校验，心跳 120 秒硬打断可能截断工具调用，运行中可取消 `steer` 产生安全点竞态，且让位 Run 被误标为 `cancelled`；
4. 前置 Run 失败或取消后缺少 `paused` 门控、顺序恢复入口、Request 级 SSE 推送与 30 秒 `ready` 队列自愈。

## 决策

- **扩展 `AgentRunRequest` 生命周期字段与唯一约束**（Alembic revision `0037_request_dispatch_lifecycle`）：
  - `status` 统一为 `queued` / `dispatched` / `cancelled` / `rejected` / `failed`；新增 `dispatched_run_id`（外键 `agent_run.id`，`ON DELETE SET NULL`）、`dispatched_at`、`error` 与 `updated_at`；
  - 新增部分唯一索引 `uq_agent_run_request_one_queued_steer_per_thread`（`status = 'queued' AND dispatch_policy = 'steer'`），保证单会话至多一条待执行 `steer`；
  - 会话历史消息分页过滤未执行的输入状态（`queued`、`cancelled`、`rejected`、`failed`）。
- **统一先入队、队头派发、`reject` 落库与毒丸隔离**：
  - 所有对话提交在 `AgentSession FOR UPDATE` 锁内检查活跃 Run、待回答中断与等待区队头，非空队列禁止新请求插队；
  - `reject` 在繁忙或队列非空时持久化 `AgentRunRequest(status='rejected')` 与输入 `Message(status='rejected')`（不绑定附件、不覆盖会话模型），返回 `rejected` 视图以保证同 `request_id` 幂等；
  - 出队转换在 `begin_nested()` 内执行并捕获单活唯一索引冲突；若冻结模型不可用，在同事务内将该请求与未绑定输入消息标为 `failed` 并记录 `error`，继续派发下一条可用队头。
- **纯安全点 `steer` 与 `completed` 终态**：
  - 仅允许对 `running` 的 `chat` Run 提交或升级 `steer`（空闲、`paused`、`pending`、`cancel_requested`、`resume` 或已存在 `steer` 均返回 `409`，重复升级同一条幂等）；
  - 移除单条空闲 `Run now` 与 Worker 120 秒宽限期硬打断，`SteerStopMiddleware` 通过 `abefore_model` 与无工具轮次的 `aafter_model` 在安全点退出；让位 Run 正常收敛为 `completed`；活跃 Run 运行中禁止取消已生效的 `steer`（返回 `409`），`paused` 或非运行态允许取消。
- **队列五态投影、Request SSE 与 30 秒自愈**：
  - 实时派生 `idle` / `running` / `interrupted` / `paused` / `ready`：无活跃 Run 与中断且最新顶层 Run（`chat`/`resume`）为 `failed`/`cancelled`，且队头 `created_at <= latest_run.finished_at` 时进入 `paused`，阻止自动派发；
  - 新增 `GET /api/agent/threads/{thread_id}/requests`、`POST /api/agent/threads/{thread_id}/requests/continue`、`GET /api/agent/runs/requests/{request_id}` 与 `GET /api/agent/runs/requests/{request_id}/events`（按 `COUNT(*)` 推送排队位置及 `run_created` / `cancelled` / `rejected` / `failed`）；
  - Worker 启动与 30 秒巡检执行 `recover_ready_queued_requests()` 补派发 `ready` 队头并跳过 `paused`；软删除会话时同步软取消遗留 `queued` 请求；前端移除盲重试轮询，接入 `paused` 头部恢复条与 Request SSE 切流。

## 替代方案

- **保留单条 `Run now` 与心跳 120 秒硬打断**：同时存在顺序恢复与跳序执行两套心智，且硬打断可能在工具调用中途截断状态；统一为安全点 `steer` 与队列级 `continue` 后状态机无特判。
- **`reject` 仅返回 `409` 不落库、沿用前端短轮询**：缺少 `reject` 幂等审计记录与派发即时通知；落库与 Request SSE 一步消除前端补偿轮询。

## 后果

- 队列顺序、暂停门控、`steer` 语义、`reject` 落库与 Request SSE 全面统一，多渠道 `RunOrigin`、完整 Manifest 快照与沙箱 `runtime_cleanup_pending` 门控保持独立不耦合。
- 升级部署需对 PostgreSQL 执行 `alembic upgrade head`（应用 `0037_request_dispatch_lifecycle`），迁移会回填历史 `dispatched_run_id`/`dispatched_at` 并将同会话多余排队 `steer` 降级为 `enqueue`。

## 验证

- 后端语法检查与单测全部通过（`test_agent_run_request_service`、`test_agent_run_request_queue`、`test_agent_run_request_dispatch`、`test_request_dispatch_runtime`、`test_thread_agent_session_service` 及 Run 核心测试集；需实库环境变量 `RUN_REQUEST_DISPATCH_TEST=1` 的 PostgreSQL 集成用例按默认跳过）。
- 前端 `tsc --noEmit`、改动文件 ESLint、对话与等待区 7 个测试文件（77 项测试）与 Vite 生产构建通过（注：全量 `npm test` 中无关模块 `KnowledgeBaseDetailPage.test.tsx` 存在既有 mock 缺失；本地开发库需在启动前执行 `alembic upgrade head`）。
- 验证入口：[请求接收](../../../../test/integration/test_agent_run_request_service.py)、[请求队列](../../../../test/integration/test_agent_run_request_queue.py)、[派发集成](../../../../test/integration/services/test_agent_run_request_dispatch.py)、[运行时边界](../../../../test/integration/test_request_dispatch_runtime.py)、[前端请求](../../../../frontend/src/api/agent-run.test.ts)、[前端等待区](../../../../frontend/src/pages/chat/components/QueuedRequestList.test.tsx)、[前端接流](../../../../frontend/src/pages/chat/ChatPage.timer.test.tsx)。
