# 系统边界与架构不变量

本文档只记录跨模块边界、存储真相与不可违反的系统不变量；目录结构、字段定义与实现细节以源码、Schema、Compose 和测试为准。

## 存储与执行分工

- **PostgreSQL**：业务状态唯一真相（用户、会话、消息、Run 与租约、模型配置、知识元数据），状态转移与终态收敛以数据库事务为准。
- **Redis / Redis Stream / ARQ**：仅作运行时通道与可重建缓存（ARQ 队列、取消信号、append-only 事件流、已启用脱敏模型目录缓存），不承接状态真相。
- **RustFS / Milvus / Neo4j**：RustFS 存原始上传文件与解析产物；Milvus 存知识分块与实体向量；Neo4j 存知识图谱节点与关系。
- **Workspace** 按用户持久保存文件。API 和 Agent 文件工具直接读写同一目录，文件生命周期独立于 Run 和 VM。
- **Sandbox Service** 通过独立 ARQ 队列接收命令，在准备执行环境前后校验 Run 租约，原子领取请求后启动命令。部署时选择 Cube MicroVM 或每条命令独立的 Docker 容器。API 和 Agent Worker 不管理执行实例，也不持有 Docker Socket。业务库不保存实例 ID，执行故障通过工具结果返回。详见[工作区与命令执行分离](docs/develop-guides/decisions/implemented/2026-12-08-sandbox-service-separation.md)。

## 核心域不变量

- **Agent**：`LeaderAgent` 统一编排工具与子代理；子角色复用共享子代理执行图，经由 Run 系统委派与追踪，不直接读写业务数据库或队列。
- **Agent 消息流**由 `BaseAgent` 原样交给会话服务。聊天和恢复共用[流解析模块](backend/service/agent_stream.py)，会话服务负责持久化和中断处理。详见[事件解析边界](docs/develop-guides/decisions/implemented/2026-12-12-agent-stream-parsing.md)。
- **Run**：长耗时执行由独立 ARQ Worker 异步消费；同一时刻一个 Run 仅由单一有效租约 Worker 执行，终态单向收敛（`completed` / `failed` / `cancelled` / `interrupted`）。队列与 `steer` / `reject` / Request SSE 边界见 [请求分发与等待队列生命周期](docs/develop-guides/decisions/implemented/2026-11-29-request-dispatch-lifecycle.md)。
- **Model**：显式使用 `provider_id:model_id` 选型并校验可用性，**不做静默降级**；请求接收时冻结运行配置快照供 Run 消费，详见 [请求配置与模型标识边界](docs/develop-guides/decisions/implemented/2026-11-27-request-model-config.md)。 密钥优先使用明文，内置供应商可回退到固定部署配置，取值规则见[供应商密钥来源](docs/develop-guides/decisions/implemented/2026-12-01-provider-api-key-env.md)。
- **Knowledge**：每个知识库显式绑定 Embedding 模型与维度；聊天附件与知识库文件分属独立边界。
- **Auth**：邮箱密码登录与 JWT 身份识别；路由鉴权、资源归属与 `ADMIN_EMAILS` 管理权限在后端路由依赖和仓储查询处独立校验，前端守卫只负责界面体验。
