# 协作会话的访问、通信与停止

状态：implemented
类型：architecture
Owner：Agent 服务、Worker 与聊天页

## 问题

同一会话可以承接他人派发的任务，也可以把任务拆分后交给其他会话。发起方需要等齐结果并汇报。用户要能在各会话间切换、回答问题、单独取消一项工作，或停止整组工作。把创建关系用作访问权限或结果回传路线，会遗漏同级和跨树协作。

## 决策

### 会话访问与用户操作

- [会话目录](../../../../backend/services/agent_service/collaboration/sessions.py)默认返回当前项目的会话摘要。`list_sessions(scope="all")` 每页返回当前用户最近更新的 10 个会话，使用 `offset` 翻页。目录不含对话正文、模型配置和问题内容。
- 同一用户可按 `thread_id` 跨项目或跨树提交任务、发消息。完整路径只在本树内解析，短名只定位直属成员。协作工具按用户和有效父子关系校验会话，按输入或轮次标识读取结果。禁止自派发、自等待和自取消。项目归属影响默认目录，不构成用户内部的隔离边界。
- [会话访问](../../../../backend/services/agent_service/sessions/access.py)按目标会话校验用户归属和删除状态。树内会话还必须能从同一用户的树根沿有效关系到达。详情、消息、排队输入、轮次、执行段、回执和流式订阅使用同一规则。目录仍以独立会话为单位，置顶和归档从目录入口操作，项目在创建会话时确定。
- `GET /api/v1/agents/sessions/{session_id}/cooperation` 以任一可访问会话为入口，返回 `root_thread_id`、`sessions` 和 `stopped`。`sessions` 包括这棵树的全部有效会话。[侧栏](../../../../frontend/src/pages/chat/components/CooperationSidebar.tsx)按当前会话标记位置，可以打开同树的其他会话。每个标签保留自己的草稿和滚动位置。
- [回答与取消](../../../../backend/api/router/public_v1/agents/controllers.py)校验目标会话、当前轮次和执行段。回答还须匹配等待点。过期操作不能作用到后继执行。客户端可省略 `root_thread_id`，传入时必须与实际树根一致。

### 工作区和会话导航

左侧历史和项目列表只展示顶层会话。每个协作会话有独立的持久标识。主页面和侧栏标签复用[会话工作区](../../../../frontend/src/pages/chat/components/SessionWorkspace.tsx)，使用相同的附件、提及、消息展示、回答与队列操作。每个实例独立保存草稿、上传状态、模型选择和订阅。协作面板由页面统一持有，标签内部的操作不会嵌套打开新面板。

[会话导航](../../../../frontend/src/pages/chat/hooks/useSessionNavigation.ts)使用 `/c/{root}` 打开根页面，`?session_id={id}` 选中协作标签。参数等于根标识时打开树概览。直接访问 `/c/{子会话标识}` 会替换为所属根页面和标签的地址。刷新、前进和后退均按当前用户可访问的树还原选中项。草稿留在打开的标签内，浏览器刷新后不会还原未发送的草稿。

[协作工具记录](../../../../frontend/src/pages/chat/components/CooperationTool.tsx)展示任务状态和目标。输入或轮次可通过回执关联到对应会话。点击后按目标会话重新校验访问范围，跨树时切换根页面。无法可靠定位目标时保留工具详情，不按相似名称猜测会话。

### 各会话的实时输出

[会话事件接口](../../../../backend/api/router/public_v1/agents/events.py)支持按会话订阅 `GET /api/v1/agents/sessions/{session_id}/events`，也可用 `run_id` 或 `input_id` 单独跟踪一次执行或一条输入。服务端校验筛选目标属于该用户和会话。跨执行段续传使用带有执行段标识的游标。

当前会话与侧栏标签共用[流式订阅逻辑](../../../../frontend/src/pages/chat/hooks/useSessionStream.ts)，分别保存消息、游标和连接。侧栏仅为打开的会话跟踪运行中和排队中的请求。切换标签会复用连接，关闭时释放连接，后台任务继续执行。

断线后先核对会话详情。同一执行段使用 `Last-Event-ID` 续传，保留已展示的正文、推理和工具参数。执行结束时读取持久化历史。如果已有后继执行，就从新执行的起点订阅。回答问题、转向和取消按目标会话当前的轮次与执行段定位。

### 任务分工与汇总

每个 Agent 共用[协作工具](../../../../backend/services/extension_service/tools/builtin/collaboration.py)。简单任务直接完成，互相独立的任务可并发派发。已有合适会话时用 `submit_input` 追加工作。需要新上下文时用 `create_session`，默认继承当前角色和模型，指定 `agent_id` 可以选择其他能力。显式选择 `mode="root"` 会创建一棵独立的树，角色必须允许公开运行。

发起方用 `wait_inputs` 等待一组 `input_id`，核对各项结果、失败和未完成项，再汇总答复。分工与总结由模型根据任务决定。[Worker](../../../../backend/worker/lease.py)根据实际等待的输入、轮次或会话通知发起方，支持同级和跨树等待。恢复时在锁内重新判断等待条件，只有已就绪或超时的等待才能继续。定期巡检处理遗漏的通知。

### 协作限制和模型上下文

管理员在“设置 → 通用 → 会话协作”查看有效值及其来源。[管理接口](../../../../backend/api/router/agents/management.py)对 `/api/agent/settings/cooperation` 的读取、写入和删除都要求管理员权限。`PUT` 用一笔事务替换两个整数，`max_cooperation_depth` 至少为 0，`max_cooperation_concurrency` 至少为 1。并发编辑以最后一次提交为准。`DELETE` 恢复部署默认值。限制适用于所有用户，并发名额按树分开计算。

[协作配置](../../../../backend/services/agent_service/repositories/cooperation_settings.py)只持久化管理员覆盖值。创建子会话时读取深度上限，Worker 在树根锁内按当前上限分配执行名额。调低额度不撤销已有租约，也不删除已有会话。调高额度后，等待中的执行在下次认领时可以使用新增名额。取消收尾不受额度限制。

[协作中间件](../../../../backend/services/agent_service/middlewares/cooperation_middleware.py)在每次模型调用前校验当前执行，更新树中位置、项目、会话、`turn_id`、`run_id` 和按队列顺序排列的 `input_ids`。输入仅来自当前用户、当前会话和本次执行的派发记录。恢复执行没有新输入时列表为空。`role` 描述会话在树中的位置，任务分工仍由发起方决定。`tree_execution_slots`、`tree_occupied_slots`、`tree_available_slots` 分别表示上限、占用数和可用数。它们是决策时的快照，实际名额以 Worker 认领结果为准。

### 消息与等待

- `submit_input` 创建任务。`send_message` 只写入定向消息，按来源轮次与工具调用标识去重。空闲成员会在下一次调用模型前收到消息。[收件箱](../../../../backend/services/agent_service/middlewares/cooperation_middleware.py)将消费游标保存在图检查点中。协作内容不能替代用户授权。
- `wait_sessions` 等待 1 到 100 个目标中任一成员的定向消息、人工提问或终态。对同一组目标，下一次将返回的 `cursor` 作为 `after_cursor` 传入。默认等待 300 秒，上限 1800 秒。等待期间释放 Worker，超时只结束本次等待。需要特定任务的最终结果时用 `wait_inputs`。
- [事件仓储](../../../../backend/services/agent_service/repositories/cooperation_events.py)在 PostgreSQL 中按用户串行写入事件，避免先分配的游标后提交导致漏读。收件箱与显式等待分别跟踪进度。

### 生命周期与整树控制

发起方结束、失败或取消后，其他会话继续运行。`cancel_turn` 只作用于指定轮次。独立根会话有自己的并发额度和停止状态。

从树中的任一有效会话向 `POST /api/v1/agents/sessions/{session_id}/events` 提交 `agent.session.tree.stop` 或 `agent.session.tree.continue`，每次新操作使用独立的 `Idempotency-Key`。在同一入口重试相同请求会重放原回执。服务端锁定会话后复核关系，已断开的会话无法发起整树操作，也不会被其影响。[整树控制](../../../../backend/services/agent_service/collaboration/runtime.py)把停止状态、取消或出队及回执写入同一事务。停止时取消已派发和等待中的轮次，将尚未派发的输入留在原队列，标记有积压的会话为暂停。执行与清理全部结束后才能恢复。已取消的任务需要重新提交。

- 用户发送新消息或选择“继续队列”时，仅恢复目标会话。已有输入按原顺序优先处理，新消息排到队尾。其他会话的积压仍暂停。系统在同一事务中核验用户操作、停止状态与清理状态，失败或重放不会额外恢复队列。
- “继续全部队列”恢复整树停止时留下的暂停队列。即使用户已恢复部分会话，此操作仍有效。因单轮取消或执行失败暂停的普通队列仍由用户单独处理。
- 消息派发、定时任务、巡检和 Worker 重启均不能代替用户解除整树暂停。`queue_paused` 持久记录每个队列的暂停状态。队列处于 `paused` 且 `paused_reason` 为空时，界面显示恢复方式。

## 替代方案

只使用环境变量需要重启所有进程才能调整限制。进程内缓存也可能令不同 Worker 使用不同额度。选择在使用时查询共享数据库，代价是创建、认领和模型调用路径增加查询。API 和 Worker 必须配置相同的部署默认值。

将每个会话都作为独立的目录入口会让同一次分工散落在历史列表中。根页面加标签保留了用户的工作上下文，代价是恢复链接时需要校验目标所属的树。只保留根会话的停止标记无法表达局部恢复，后台补派也可能误启动其他会话的旧任务，因此另存会话级暂停状态。

轮询完整历史会重复传输旧消息，也会延迟显示增量内容。按成员订阅会占用更多连接，所以侧栏将订阅范围限制在用户打开的标签内。

只允许向直属成员派发能够简化授权，但兄弟成员需要主会话中转消息。将所有消息写入输入队列容易触发额外模型调用。沿委派链自动取消适用于完全从属于调用方的临时任务，无法保留已被用户接管的会话。

## 后果

- 协作树响应将 `members` 改为 `sessions`，同时返回 `root_thread_id`。前端和 API 需同步升级。
- 在启用新版 API 和 Worker 前执行 `alembic upgrade head`。[0049](../../../../migrate/versions/0049_cooperation_events.py)创建事件表，[0050](../../../../migrate/versions/0050_cooperation_runtime.py)保存根会话的停止状态。旧树默认可运行。避免新旧 Worker 混用。回退前先处理等待中的会话并备份数据，降级会移除消息记录和停止状态。
- [迁移 0053](../../../../migrate/versions/0053_cooperation_queue_pause.py)为停止树中有积压的会话回填 `queue_paused`。降级前先处理剩余暂停队列，回退到 0052 会删除标记。部署步骤见[开发指南](../../development.md)。
- [迁移 0054](../../../../migrate/versions/0054_cooperation_settings.py)新增空的 `cooperation_settings` 表。升级保留原有部署默认值。回退会丢失管理员覆盖值，先记录所需配置。
- `MAX_COOPERATION_DEPTH` 默认 2，根为第 0 层。设为 0 禁止创建子会话。限制只在创建时检查，已有深层成员仍可访问。`MAX_COOPERATION_CONCURRENCY` 默认 4，按树计算，包含根会话。超出上限的执行等名额释放后再认领。
- 各会话可以继续独立消耗模型和 Worker 资源。用户需要结束整组工作时使用“停止全部”。

## 验证

[管理接口测试](../../../../test/integration/agent/test_cooperation_settings.py)覆盖权限、输入校验、持久化和恢复默认值。[通用设置测试](../../../../frontend/src/layouts/MainLayout/components/Settings.test.tsx)覆盖管理员入口、失败重试和保存。真实服务测试还验证调整额度时的租约和模型实际收到的执行上下文。

[模型与访问测试](../../../../test/integration/agent/test_collaboration_model_binding.py)覆盖专用 Agent 跨树汇总、跨用户隔离、失效关系与工具重放。[HTTP 测试](../../../../test/integration/agent/test_turn_resources.py)覆盖用户直接操作成员、成员订阅授权和过期事件。[协作集成测试](../../../../test/integration/services/test_agent_collaboration.py)验证消息唤醒、游标与检查点恢复。[并发测试](../../../../test/integration/services/test_cooperation_runtime.py)验证并发认领、整树停止与队列恢复。[侧栏测试](../../../../frontend/src/pages/chat/components/CooperationSidebar.test.tsx)覆盖独立附件、并行输出、断线续传、后继执行和关闭连接。[路由测试](../../../../frontend/src/pages/chat/hooks/useSessionNavigation.test.tsx)覆盖跨树跳转、刷新和失效链接。[工具测试](../../../../frontend/src/pages/chat/components/CooperationTool.test.tsx)覆盖等待、回执关联与导航。
