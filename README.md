<!-- markdownlint-disable MD033 MD041 -->

<div align="center">

<img src="frontend/src/assets/logo.svg" alt="agent-stack logo" width="64">

# agent-stack

基于 FastAPI、LangGraph 和 React 的多智能体应用，用于技术学习与工程实践。

</div>

## 当前系统

Web 端提供登录、会话和聊天界面。FastAPI 接收请求，派发时创建 Turn 和 Run，Redis/ARQ Worker 执行任务，Redis Stream 承载运行事件并由 API 通过 SSE 返回给前端。PostgreSQL 保存用户、会话、消息和 Run 状态。

每个 Agent 都可以通过同一组工具发起协作，使用独立会话和检查点执行任务。入口可见性由 `internal_only` 控制。新对话默认使用可用公开列表中的首个 Agent，已有会话沿用原绑定。

| 预设 Agent | 当前职责 |
| --- | --- |
| `LeaderAgent` | 默认对话入口，按需调用工具与其他 Agent |
| `SearchAgent` | 网络与知识库检索 |
| `CitationAgent` | 核对回答声明与检索证据 |
| `ImageProcessingAgent` | 装配已配置的图像处理 MCP 工具，并校验工具返回的内嵌单帧图像能否完整解码 |

知识模块负责文件解析、切块、索引与检索；RustFS 保存文件和解析产物，Milvus 保存向量索引。工作区文件由 API 和 Agent Worker 直接访问。同一项目共享文件，普通聊天有独立目录。项目挂载接入前，聊天不提供命令执行工具。MCP 服务需单独部署并在 `.env` 中配置，未配置时相应工具不可用。

## 系统结构

以下按职责展示当前已有模块。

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
| `backend/api/` | FastAPI 入口、接口模型、路由与中间件 |
| `backend/service/` | 后端业务服务 |
| `backend/worker/` | ARQ Worker 与任务入口 |
| `backend/sandbox/` | 沙箱命令消费与执行 |
| `backend/workspace/` | 工作区路径与文件操作 |
| `backend/agents/` | Agent 定义和执行图、会话、请求、Turn、Run 与协作服务 |
| `backend/extensions/` | 工具、Skill、MCP 各自的服务和仓储 |
| `backend/knowledge/` | 文件处理和知识检索 |
| `backend/database/`、`backend/storage/` | 数据库仓储与基础设施适配 |
| `docker/cube/` | CubeSandbox 部署、预检和运行验收 |
| `frontend/` | React 前端 |
| `migrate/` | Alembic 数据库迁移 |
| `docker-compose.yml`、`docker/` | 服务编排与镜像配置 |

## 本地启动

需要 Python 3.13+、uv、Docker Compose 和 Node.js/npm。先把 `.env.template` 复制为 `.env`，填写实际使用的模型及外部工具配置：

```powershell
Copy-Item .env.template .env
uv sync
docker compose up -d postgres redis rustfs milvus
# 仅适用于已有 Alembic 基线且尚无项目和会话的数据库
uv run --no-sync alembic upgrade head
docker compose up -d --build api agent-worker task-worker
```

首次启动空数据库时，历史迁移 `0002` 依赖已有的会话表。跳过上面的升级命令，先执行 `docker compose up -d --build agent-worker`，等 Worker 完成建表，确认是全新数据库且表结构与当前代码一致后执行 `uv run --no-sync alembic stamp head`，然后启动 API 和任务进程。迁移 `0045_project_workdir` 不支持已有项目或会话的数据升级。此类部署请保留原库，使用独立新库。

知识文件上传后默认交给独立任务进程解析。使用 Compose 自带的 RustFS 时在开发环境配置 `MINIO_ENDPOINT=rustfs:9000`，详见[知识任务和定时计划](docs/develop-guides/development.md#知识任务和定时计划)。

打开[工作区](docs/develop-guides/development.md#项目工作区)即可管理个人文件。工作区数据默认在 `./docker/volumes/agent-stack/threads`，备份时请包含该目录。文件操作无需启动沙箱服务。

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
