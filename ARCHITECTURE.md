# 系统边界与架构不变量

本文档只记录跨模块边界、存储真相与不可违反的系统不变量；目录结构、字段定义与实现细节以源码、Schema、Compose 和测试为准。

## 业务服务与运行进程

[`backend/services/`](backend/services/) 按能力划分 Agent、Knowledge、Extension、Model、Workspace 和 Identity。服务之间通过包入口或公开模块调用，各自管理业务仓储。路由和中间件负责 HTTP 适配。多个服务可以共用调用方的数据库会话，事务边界由业务操作决定。API、Worker 和独立的 [Sandbox](backend/sandbox/) 按运行职责部署。详见[后端业务服务边界](docs/develop-guides/decisions/implemented/2026-12-27-backend-services.md)。

## 存储与执行分工

- **PostgreSQL**：业务状态唯一真相（用户、会话、消息、Run 与租约、模型配置、知识元数据），状态转移与终态收敛以数据库事务为准。部署时 [app-init](backend/bootstrap/app.py) 运行 [Alembic](migrate/) 和 LangGraph 各自的迁移，检查必需表并补齐共享预设。Compose 等待初始化成功再启动业务服务。API 和 Worker 启动时核对业务库版本。详见[数据库基线](docs/develop-guides/decisions/implemented/2026-12-29-database-baseline.md)。
- **Redis / Redis Stream / ARQ**：仅作运行时通道与可重建缓存（ARQ 队列、取消信号、append-only 事件流、已启用脱敏模型目录缓存、[MCP 工具发现清单](docs/develop-guides/decisions/implemented/2026-12-27-mcp-catalog.md)），不承接状态真相。
- **RustFS / Milvus / Neo4j**：RustFS 存原始上传文件与解析产物；Milvus 存知识分块与实体向量；Neo4j 存知识图谱节点与关系。
- **Workspace** 按用户持久保存文件。[全局文件页](docs/develop-guides/decisions/implemented/2026-12-27-workspace-files.md)访问本人根目录，目录删除保护现有项目和会话绑定。会话 API 和 Agent 文件工具直接读写同一绑定目录，文件生命周期独立于 Run 和 VM。聊天提及沿用原有授权，附件另存后形成独立的工作区文件。详见[聊天资源与回答引用](docs/develop-guides/decisions/implemented/2026-12-23-chat-resources.md)。
- **Sandbox Service** 通过独立 ARQ 队列接收命令，在准备执行环境前后校验 Run 租约，原子领取请求后启动命令。Cube 按用户和挂载的 Agent 技能视图复用 MicroVM。Docker 为首次执行命令的 Run 创建容器，用容器名和标签关联 Run 和执行归属。同一用户的多个 Run 可并行，同一容器内的命令分别占用名额并独立取消。[命令登记](backend/sandbox/docker_runtime.py)记录每条活动命令的期限和取消状态。沙箱服务按进程组停止单条命令，Run 结束或租约失效时回收整个容器。API 和 Agent Worker 无需访问 Docker Socket。详见[工作区与命令执行分离](docs/develop-guides/decisions/implemented/2026-12-08-sandbox-service-separation.md)。

## 核心域不变量

- **Agent 会话**通过 `agent_session_id` 关联消息和 Run。Thread 接口、历史链接和 LangGraph 检查点共用稳定的 `thread_id`。服务端按用户归属校验会话访问权限。
- **API 模型** 集中在各路由目录的 `schemas.py`。与服务共享的类型由业务模块定义，在对应路由的模型文件中显式导出。详见[按使用范围组织 API 模型](docs/develop-guides/decisions/implemented/2026-12-23-api-schemas.md)。
- **Agent API** 将管理入口放在 `/api/agent`，聊天页通过 `/api/v1/agents/sessions` 管理会话，在会话内读取轮次、提交输入并订阅事件。详见 [Agent 会话 API](docs/develop-guides/decisions/implemented/2026-12-22-agent-session-api.md)。
- **Agent 协作**共用[工具、Skill 和 MCP 扩展](docs/develop-guides/decisions/implemented/2026-12-15-agent-extensions.md)。同一用户的有效会话可按标识跨树通信和委派。发起方按输入标识收集结果并汇总。会话独立运行，单轮取消仅影响目标轮次。根页面和协作标签共用[会话工作区](frontend/src/pages/chat/components/SessionWorkspace.tsx)，按会话和执行段分别订阅与续传。[会话导航](frontend/src/pages/chat/hooks/useSessionNavigation.ts)在所属树内还原选中标签。管理员可在通用设置调整协作深度和每棵树的并发上限。API 和 Worker 从[共享配置](backend/services/agent_service/repositories/cooperation_settings.py)读取生效值。树根标识并发和停止的范围，任一有效会话都可查看和控制所属树。整树停止后的待办按会话持久暂停，用户可以单独恢复或继续全部队列。详见[协作会话的访问、通信与停止](docs/develop-guides/decisions/implemented/2026-12-23-session-cooperation.md)。
- **[应用接入](docs/develop-guides/decisions/implemented/2026-12-27-api-apps.md)** 通过 `/api/api-apps` 管理本人应用。`/api/app/v1` 单独校验应用密钥和已登记的终端用户，以独立 UID 访问绑定智能体的顶层会话、文本输入和轮次结果。
- **[AgentInput](docs/develop-guides/decisions/implemented/2026-12-29-agent-input.md)** 保存原始输入和排队状态。调度消费时先创建 Run，再在同一事务内创建用户消息、绑定附件并记录消费归属。排队、拒绝、消费前取消或失败的输入不产生会话消息。
- **Turn** 在派发首个输入时创建，每个会话最多有一个开放轮次。[TurnService](backend/services/agent_service/execution/turns.py) 负责轮次查询、恢复与取消。[创建服务](backend/services/agent_service/execution/run_creation.py)绑定当前执行，[结算服务](backend/services/agent_service/execution/run_lifecycle.py)在同一事务内保存回答、执行状态和结果归属。详见[轮次与输入回执](docs/develop-guides/decisions/implemented/2026-12-22-turn-resources.md)。转向与人工恢复在同一轮创建新 Run。[协作等待](docs/develop-guides/decisions/implemented/2026-12-22-cooperation-sessions.md)将检查点和等待条件写入原轮次，结束执行并释放 Worker 租约。子任务就绪或超时后在同一轮次创建恢复 Run。
- **Skill** 的内容、授权和 Agent 关联保存在 PostgreSQL。Worker 为当前用户和角色准备只读 `/skill`，文件工具和命令沙箱使用同一份内容。预加载或成功读取技能清单后，模型才能使用依赖的已授权工具。[授权中间件](backend/services/agent_service/middlewares/authorization.py)在模型和工具调用时复核身份、租约及资源范围。每个 Run 记录[实际选中的技能和内容摘要](docs/develop-guides/decisions/implemented/2026-12-19-skill-context.md)，重试时核对。[历史版本](docs/develop-guides/decisions/implemented/2026-12-27-skill-versions.md)仅向管理者开放，恢复时保留当前授权和关联。详见 [Skill 安装、授权与 Agent 读取](docs/develop-guides/decisions/implemented/2026-12-14-agent-skills.md)。
- **[个人 MCP](docs/develop-guides/decisions/implemented/2026-12-27-personal-mcp.md)** 仅访问部署批准的远端服务。API 和 Worker 按当前用户隔离配置与加密凭据。主、子智能体在角色选择全部服务时装配该用户启用的工具，出站前复核授权，个人工具不进入共享缓存。
- **[视觉 MCP](docs/develop-guides/decisions/implemented/2026-12-29-vision-mcp.md)** 作为独立公共服务按任务部署。Worker 通过通用图片工具按审批和工作区权限发送选定图片，将报告和校验后的产物写回当前目录。
- **[回答反馈](docs/develop-guides/decisions/implemented/2026-12-27-answer-feedback.md)** 仅由会话所有者对已完成轮次的最终回答提交、修改或撤销。管理员汇总每项只展示用户提交的评分与说明。
- **Agent 消息流**由 `BaseAgent` 将 LangGraph v3 事件封装为 [AgentStreamMessage](backend/services/agent_service/stream_message.py)，通过 [agent.session 事件类型](backend/services/agent_service/event_types.py)区分正文、推理、工具和状态，工具结局取自[工具中间件](backend/services/agent_service/middlewares/tool_lifecycle.py)的最终返回值。[执行服务](backend/services/agent_service/execution/runner.py)为每次 Run 创建一个[消息审计器](backend/services/agent_service/execution/message_audit.py)，将审计后的会话更新交给 Worker。聊天和恢复共用[流解析模块](backend/services/agent_service/execution/agent_stream.py)与[检查点消息转换](backend/services/agent_service/execution/checkpoint_messages.py)。详见[事件解析边界](docs/develop-guides/decisions/implemented/2026-12-12-agent-stream-parsing.md)。
- **工具执行**按 Run 和工具调用编号写入一条审计消息，关联发起调用的模型消息。不同执行段可以复用同一编号。审批恢复时仅沿同轮的中断执行链匹配原始声明。详见[工具执行归属与历史查询](docs/develop-guides/decisions/implemented/2026-12-31-tool-execution.md)。
- **Run** 由 ARQ Worker 以独占租约执行。未认领的 Run 按原 ID 补投，执行中失联的 Run 到期后按失败或已申请的取消结算。清理完成前阻止同会话后继执行。详见[故障收尾与重启恢复](docs/develop-guides/decisions/implemented/2026-12-24-run-recovery.md)。转向时旧段进入 `yielded`，普通完成要求有效回答与 `completed` 同时提交。失败、取消和提问分别进入 `failed`、`cancelled` 和 `interrupted`。详见[轮次结算](docs/develop-guides/decisions/implemented/2026-12-21-turn-lifecycle.md)与[请求队列](docs/develop-guides/decisions/implemented/2026-11-29-request-dispatch-lifecycle.md)。
- **模型与运行配置** 使用 `provider_id:model_id` 选型并校验可用性。会话、输入和 Run 各持一份 `config_snapshot`。单次覆盖不修改会话默认值。同轮转向和恢复继承前段配置。Worker 构图前记录运行清单，同一 Run 重试时核对完整指纹。详见[请求配置与模型标识边界](docs/develop-guides/decisions/implemented/2026-11-27-request-model-config.md)。密钥优先使用明文，内置供应商可回退到固定部署配置，取值规则见[供应商密钥来源](docs/develop-guides/decisions/implemented/2026-12-01-provider-api-key-env.md)。
- **知识任务与定时计划** 表结构和事务边界见[决策记录](docs/develop-guides/decisions/implemented/2026-12-12-task-service-schedules.md)。知识任务由独立进程领取和续租。每个 Agent Worker 启动时都运行[调度器和恢复巡检](docs/develop-guides/decisions/implemented/2026-12-24-run-recovery.md#定时计划)，将到期时刻和触发记录一起持久化，再按稳定的请求 ID 提交到会话队列。
- **Knowledge** 按知识库锁定嵌入模型，首次建立集合时确定维度。向量、关键词与混合检索共用[检索配置与引用规则](docs/develop-guides/decisions/implemented/2026-12-21-knowledge-retrieval.md)。检索测试的临时选项只影响当前请求。PostgreSQL 记录导入回执、文档修订、分块和抽取证据、发布代次与评估数据。[工作台](backend/services/knowledge_service/access.py)以服务端身份和显式共享范围授权。检索工具逐次核对会话选择与库归属。聊天附件与知识库文件分属独立边界。详见[知识文档的任务、发布与读取边界](docs/develop-guides/decisions/implemented/2026-12-14-knowledge-publication.md)。
- **Auth**：邮箱密码登录与 JWT 身份识别。令牌绑定用户 UID 和密码版本，[本人改密](docs/develop-guides/decisions/implemented/2026-12-27-account-security.md)后旧令牌在下次鉴权时失效。路由鉴权、资源归属与 `ADMIN_EMAILS` 管理权限在后端路由依赖和仓储查询处独立校验，前端守卫只负责界面体验。
  [个人 API 密钥](docs/develop-guides/decisions/implemented/2026-12-27-personal-api-keys.md)按请求方法和路由授予公开智能体目录或本人知识库只读能力。改密、停用和撤销在后续请求鉴权时生效。
  [用户管理](docs/develop-guides/decisions/implemented/2026-12-27-user-admin.md)仅向管理员开放。管理员只能启停普通成员，登录与后续请求鉴权读取数据库中的启用状态。
  [部门管理](docs/develop-guides/decisions/implemented/2026-12-27-departments.md)由站点管理员维护。知识域按启用部门计算成员归属和部门授予的管理权，独立知识角色单独保留。
