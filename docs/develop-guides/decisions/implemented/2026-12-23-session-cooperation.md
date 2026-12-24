# 协作会话的访问、通信与停止

状态：implemented
类型：architecture
Owner：Agent 服务、Worker 与聊天页

## 问题

主会话可以同时委派多项工作。用户需要在成员之间切换、直接回答问题，也需要在主会话结束后继续处理其他任务。把进度通知当成新输入会意外启动下一轮。只靠调用关系判断取消范围，还可能终止其他会话正在使用的工作。

## 决策

### 会话访问与用户操作

- [会话目录](../../../../backend/agents/services/cooperation_sessions.py)默认返回当前项目的会话摘要。`list_sessions(scope="all")` 每页返回当前用户最近更新的 10 个会话，使用 `offset` 翻页。目录不含对话正文、模型配置和问题内容。
- 同一用户可按 `thread_id` 跨项目或跨树提交任务、发消息。完整路径只在本树内解析，短名只定位直属成员。协作工具按用户和有效父子关系校验会话，按输入或轮次标识读取结果。禁止自派发、自等待和自取消。项目归属影响默认目录，不构成用户内部的隔离边界。
- `GET /api/v1/agents/sessions/{root}/cooperation` 返回 `members` 和 `stopped`。[聊天侧栏](../../../../frontend/src/pages/chat/components/CooperationSidebar.tsx)展示成员状态、是否有排队输入和待回答问题。成员标签独立保留草稿和滚动位置。用户可以查看已有成员、排队追问或在运行中追加指令，沿用成员绑定的模型。内部角色仍不能由用户直接创建为根会话。
- [会话事件](../../../../backend/api/router/public_v1/agents/controllers.py)对成员回答和取消校验根会话、当前轮次和执行段。回答还要匹配等待点。过期操作不能作用到后继执行。

### 消息与等待

- `submit_input` 创建任务。`send_message` 只写入定向消息，按来源轮次与工具调用标识去重。空闲成员会在下一次调用模型前收到消息。[收件箱](../../../../backend/agents/middlewares/cooperation_middleware.py)将消费游标保存在图检查点中。协作内容不能替代用户授权。
- `wait_sessions` 等待 1 到 100 个目标中任一成员的定向消息、人工提问或终态。对同一组目标，下一次将返回的 `cursor` 作为 `after_cursor` 传入。默认等待 300 秒，上限 1800 秒。等待期间释放 Worker，超时只结束本次等待。需要特定任务的最终结果时用 `wait_inputs`。
- [事件仓储](../../../../backend/agents/repositories/cooperation_events.py)在 PostgreSQL 中按用户串行写入事件，避免先分配的游标后提交导致漏读。收件箱与显式等待分别跟踪进度。

### 生命周期与整树控制

父会话结束、失败或取消后，其他会话继续运行。`cancel_turn` 只作用于指定轮次。独立根会话有自己的并发额度和停止状态。

向 `POST /api/v1/agents/sessions/{root}/events` 提交 `agent.session.tree.stop` 或 `agent.session.tree.continue`，每次新操作使用独立的 `Idempotency-Key`。相同请求重放原回执。[整树控制](../../../../backend/agents/services/cooperation_runtime.py)把停止状态、取消或出队及回执写入同一事务。停止时取消已派发和等待中的轮次，保留尚未派发的排队输入，拒绝新任务。等待取消完成后才能继续。继续只恢复队列，已取消任务需重新提交。

## 替代方案

只允许向直属成员派发能够简化授权，但兄弟成员需要主会话中转消息。将所有消息写入输入队列容易触发额外模型调用。沿委派链自动取消适用于完全从属于调用方的临时任务，无法保留已被用户接管的会话。

## 后果

- 在启用新版 API 和 Worker 前执行 `alembic upgrade head`。[0049](../../../../migrate/versions/0049_cooperation_events.py)创建事件表，[0050](../../../../migrate/versions/0050_cooperation_runtime.py)保存根会话的停止状态。旧树默认可运行。避免新旧 Worker 混用。回退前先处理等待中的会话并备份数据，降级会移除消息记录和停止状态。
- `MAX_COOPERATION_DEPTH` 默认 2，根为第 0 层。设为 0 禁止创建子会话。限制只在创建时检查，已有深层成员仍可访问。`MAX_COOPERATION_CONCURRENCY` 默认 4，按树计算，包含根会话。超出上限的执行等名额释放后再认领。
- 成员可以继续独立消耗模型和 Worker 资源。用户需要结束整组工作时使用“停止全部”。

## 验证

[模型与访问测试](../../../../test/integration/test_collaboration_model_binding.py)覆盖跨树、跨用户、失效关系与工具重放。[HTTP 测试](../../../../test/integration/test_turn_resources.py)覆盖用户直接操作成员和过期事件。[协作集成测试](../../../../test/integration/services/test_agent_collaboration.py)验证消息唤醒、游标与检查点恢复。[并发测试](../../../../test/integration/services/test_cooperation_runtime.py)验证并发认领、整树停止与队列恢复。[侧栏测试](../../../../frontend/src/pages/chat/components/CooperationSidebar.test.tsx)覆盖成员切换和控制操作。
