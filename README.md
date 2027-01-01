<!-- markdownlint-disable MD033 MD041 -->

<div align="center">

<img src="frontend/src/assets/logo.svg" alt="agent-stack logo" width="64">

# agent-stack

基于 FastAPI、LangGraph 和 React 的多智能体应用，用于技术学习与工程实践。

</div>

## 当前系统

Web 端提供登录、会话和聊天界面。FastAPI 接收请求，派发时创建 Turn 和 Run，Redis/ARQ Worker 执行任务，Redis Stream 承载运行事件并由 API 通过 SSE 返回给前端。PostgreSQL 保存用户、会话、消息和 Run 状态。

每个 Agent 都可以按任务需要发起协作。彼此独立的工作可由多个会话并行执行，发起方等待各项结果并汇总。每个会话独立保存上下文和检查点。入口可见性由 `internal_only` 控制。新对话默认使用可用公开列表中的首个 Agent，已有会话沿用原绑定。

| 预设 Agent | 当前职责 |
| --- | --- |
| `LeaderAgent` | 默认对话入口，按需调用工具与其他 Agent |
| `search_agent` | 网络与知识库检索，整理来源和证据 |

其他分工使用 `create_session` 描述任务。省略 `agent_id` 时沿用当前会话的配置和模型，指定时可使用资料检索或管理员配置的角色。发起方核对引用，图像任务可直接使用已授权的图片和 MCP 工具。

知识模块负责文件解析、切块、索引与检索；RustFS 保存文件和解析产物，Milvus 保存向量索引。工作区文件由 API 和 Agent Worker 直接访问。执行命令时，Agent Worker 通过独立 ARQ 队列交给 Sandbox Service，由该服务按部署配置调用 CubeSandbox 或 Docker。MCP 服务需单独部署并在 `.env` 中配置，未配置时相应工具不可用。

## 系统结构

[六个业务服务](docs/develop-guides/decisions/implemented/2026-12-27-backend-services.md)通过进程内 Python 接口协作。API、Agent Worker、知识任务进程和沙箱服务各自保留启动入口。

### 交互与 Run

```mermaid
flowchart TB
    Run[交互与 Run] --> Web[React 登录、会话与聊天]
    Run --> API[FastAPI]
    Run --> Worker[Redis / ARQ Worker]
    Run --> Events[Redis Stream / SSE]
    Run --> PG[(PostgreSQL 业务状态)]
```

### Agent 编排

```mermaid
flowchart TB
    A[当前会话] -->|spawn_agent| B[新会话]
    A -->|send_task| C[已有空闲会话]
    B --> T[新 Turn]
    C --> T
    T --> R[首个 Run]
    R -->|人工中断后恢复| S[同一 Turn 的新 Run]
    R -->|完成| E[轮次结果]
    S -->|完成| E
    E -->|唤醒等待者| A
```

### 数据与工具

```mermaid
flowchart TB
    Data[数据与工具] --> Knowledge[知识处理、RustFS 与 Milvus]
    Data --> Workspace[持久工作区]
    Data --> Sandbox[Sandbox Service]
    Sandbox --> Cube[CubeSandbox]
    Sandbox --> Docker[Docker 临时容器]
    Data --> MCP[已配置的外部 MCP 服务]
```

| 目录 | 职责 |
| --- | --- |
| [`backend/api/`](backend/api/) | FastAPI 入口、接口模型、路由与中间件 |
| [`backend/bootstrap/`](backend/bootstrap/) | 部署时初始化业务表、LangGraph 和共享预设 |
| [`backend/services/agent_service/`](backend/services/agent_service/) | Agent、会话与执行、协作、项目、聊天附件和定时计划 |
| [`backend/services/knowledge_service/`](backend/services/knowledge_service/) | 知识库管理、文件处理、检索、图谱、评估和后台任务 |
| [`backend/services/extension_service/`](backend/services/extension_service/) | 工具、Skill 和 MCP 的注册、授权与调用 |
| [`backend/services/model_service/`](backend/services/model_service/) | 供应商配置、模型目录和对话、嵌入、重排适配 |
| [`backend/services/workspace_service/`](backend/services/workspace_service/) | 工作目录、文件操作与文件提及 |
| [`backend/services/identity_service/`](backend/services/identity_service/) | 注册、登录、令牌校验与平台角色 |
| [`backend/worker/`](backend/worker/) | Agent Worker 和知识任务进程入口 |
| [`backend/sandbox/`](backend/sandbox/) | 独立沙箱服务、命令消费、执行与实例管理 |
| [`backend/infrastructure/`](backend/infrastructure/) | 数据库、存储、队列、日志与追踪 |
| [`backend/shared/`](backend/shared/)、[`backend/configs/`](backend/configs/) | 共用辅助代码和部署配置 |
| `docker/cube/` | CubeSandbox 部署、预检和运行验收 |
| `frontend/` | React 前端 |
| `migrate/` | Alembic 数据库迁移 |
| `docker-compose.yml`、`docker/` | 服务编排与镜像配置 |

## 本地启动

需要 Python 3.13+、uv、Docker Compose 和 Node.js/npm。先把 `.env.template` 复制为 `.env`，填写实际使用的模型及外部工具配置：

```powershell
Copy-Item .env.template .env
uv sync
docker compose up -d --wait postgres redis rustfs milvus
docker compose up -d --build api agent-worker task-worker
```

空库和已采用 [`0001_initial`](migrate/versions/0001_initial.py) 的数据库共用上述命令。Compose 自动运行 [`app-init`](backend/bootstrap/app.py)，完成升级、检查表并补齐预设后才启动业务服务。失败时查看 `docker compose logs app-init`。**已有旧版本或未登记版本的业务库，先按[旧迁移链切换](docs/develop-guides/development.md#旧迁移链切换)完成备份和结构核对。**

知识文件上传后默认交给独立任务进程解析。使用 Compose 自带的 RustFS 时在开发环境配置 `MINIO_ENDPOINT=rustfs:9000`，详见[知识任务和定时计划](docs/develop-guides/development.md#知识任务和定时计划)。

上面的服务可直接使用工作区。需要执行 Shell 命令时，先为 Worker 和沙箱服务设置相同的 `SANDBOX_SERVICE_SECRET`。默认按 [CubeSandbox 指南](docker/cube/README.md) 准备节点和模板，再运行 `docker compose up -d --build agent-worker sandbox-service`。使用本机 Docker 的步骤见 [Docker 执行后端](docs/develop-guides/development.md#docker-执行后端)。

另开终端启动前端：

```powershell
cd frontend
npm ci
npm run dev
```

Compose 数据卷默认位于宿主机 `/var/lib/agent-stack/volume/`（通过 `AGENT_STACK_DATA_DIR` 配置），对象存储由 RustFS 提供。更多命令见[开发指南](docs/develop-guides/development.md)。

## 界面预览

![聊天主界面](docs/frontend-main.png)

![登录界面](docs/frontend-home.png)

## 文档

- [系统边界与架构不变量](ARCHITECTURE.md)
- [开发与部署指南](docs/develop-guides/development.md)
- [文档与决策规范](docs/develop-guides/documentation-guidelines.md)
- [贡献规范](CONTRIBUTING.md)
