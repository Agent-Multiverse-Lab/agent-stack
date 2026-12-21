# 开发指南

本文档集中记录本地开发、服务启动、数据库迁移、生产部署和定向验证命令。

## 后端 API

```bash
uv sync
uv run --no-sync python -m backend.api.main
```

## ARQ Worker

```bash
uv run --no-sync python -m backend.worker.worker_main
```

本地和 Docker Compose 使用同一个 [Python 启动入口](../../backend/worker/worker_main.py)，
由入口初始化 ARQ 日志并启动 [ArqWorker](../../backend/worker/app.py)。Worker 从待启动
job 中跳过本进程仍在执行的任务，其余任务继续使用 ARQ 的 Redis 抢占与并发控制。
VS Code 调试配置的 `module` 使用 `backend.worker.worker_main`。

## 知识任务和定时计划

已有数据库升级时先暂停知识库写入，等在途任务结束后停止旧 Worker。检查同一用户下的库名、同目录下的文件名和文件夹名是否各自唯一。[迁移 0040](../../migrate/versions/0040_knowledge_publication.py) 遇到重名会停止并提示表和分组字段，确认要保留的名称并改名后再升级。回退前须处理已发布的新代次索引并等待外部清理完成。

执行 `uv run --no-sync alembic upgrade head` 更新表结构，再启动新版 API、Agent Worker 和独立任务进程。Compose 内访问自带 RustFS 时，开发环境使用 `MINIO_ENDPOINT=rustfs:9000`。API 和任务进程必须指向同一个数据库和对象存储。

```bash
uv run --no-sync python -m backend.worker.task_worker
```

- 上传到 `POST /api/knowledge/bases/{kb_id}/files` 后保存响应的 `task_id`。表单传入 `auto_parse=false` 可只保存原文件。默认解析完成后需要显式确认入库。
- 以下路径相对 `/api/knowledge/bases/{kb_id}`。向 `files/{file_id}/parse`、`files/{file_id}/index` 或 `files/{file_id}/extract` 提交 POST 请求时，返回 202 和任务详情。向 `tasks/pending/parse` 或 `tasks/pending/index` 提交 POST 请求可处理登记时未被占用的待办。具体复用条件见[任务与发布边界](decisions/implemented/2026-12-14-knowledge-publication.md)。
- 从 `GET files/{file_id}/markdown` 取得 `revision`。编辑时向同一路径 PUT 提交 `markdown` 和 `expected_revision`。从原文件重新生成时向 `POST files/{file_id}/reparse` 提交 `expected_revision`。仅允许状态为 `parsed` 或 `indexed` 且无活动任务的文件。收到 409 后重新读取文档和任务状态。成功后需重新入库。
- 使用内置 `knowledge_search` 时，在 `POST /api/agent/threads` 或 `PATCH /api/chat/thread/{thread_id}` 的 `metadata.knowledge_base_ids` 中传入所选个人库 ID 数组。更新时保留其他会话元数据，清空数组可撤销选择。
- `GET /api/tasks?operation=parse&status=running` 列出当前用户的解析任务，可按知识库过滤和分页。用 `GET /api/tasks/{task_id}` 轮询进度。单文件查看 `stage`，批次查看 `completed`、`total` 和 `failed`，其中已处理数包含失败项。逐项错误位于 `results`。通过 `POST /api/tasks/{task_id}/cancel` 申请取消，通过 `POST /api/tasks/{task_id}/retry` 重试解析并获取新任务 ID。
- 任务进程每次执行一个任务，可增加副本。单次超时由 `TASK_TIMEOUT_SECONDS` 控制，默认 3600 秒。进程意外中止后，租约到期的解析和入库任务可由其他进程接管。同一进程也处理外部存储清理，连续失败时检查 `knowledge_cleanup` 的错误信息和下次重试时间。
- API 与 Agent Worker 同时启用 `ENABLE_RUN_QUEUE=true` 后，通过 `POST /api/agent/schedules` 给已有会话安排消息。传入 `thread_id`、`query` 和带时区的未来 `start_at`，如 `2027-01-01T09:00:00+08:00`。省略 `interval_minutes` 时执行一次，传入 `1440` 时每隔 24 小时触发。省略 `model_spec` 时沿用触发时会话的模型。固定间隔按实际经过时间计算。
- `GET /api/agent/schedules` 查看计划，向 `/api/agent/schedules/{schedule_id}` 发起 GET、PATCH 或 DELETE，分别查看详情、切换 `enabled` 或删除。根据 `last_request_id` 访问 `GET /api/agent/runs/requests/{request_id}` 查看执行结果。调度器空闲时每 5 秒检查一次。

将 `TASK_TEST_POSTGRES_URL` 指向允许创建临时 schema 的独立测试库，使用 SQLAlchemy asyncpg 连接串。以下命令运行[任务中心与文档发布测试](../../test/integration/services)、定时计划和存储适配测试。

```bash
uv run --no-sync python -m pytest -q test/integration/services test/unit/test_agent_schedule.py test/unit/test_knowledge_storage.py test/test_knowledge_workspace.py
```

## 项目工作区

1. 首次部署按 [README](../../README.md#本地启动) 初始化新库。已有基线库在升级到 `0045_project_workdir` 前必须确认 `project` 和 `agent_session` 均为空。迁移不会清空或转换已有数据。
2. 本地进程从仓库根启动，`USER_DATA_DIR` 默认指向 `./docker/volumes/agent-stack/threads`。Compose 将同一目录挂到 API 和 Agent Worker 的 `/app/user-data`。不同主机运行时须使用同一份持久存储。
3. 登录后打开 `/workspace`，依次创建 `projects` 和子文件夹。在侧栏新建项目，进入该文件夹后保存。在项目内新建两次对话，验证上传、预览和下载可跨会话使用。普通新对话从独立任务目录开始。
4. 重启 API 和 Worker 后检查文件。临时移走项目文件夹，再打开原会话，历史仍可查看。恢复原路径后点击重试。

`POST /api/projects` 接受 `request_id`、`name` 和 `workdir`，例如 `{"request_id":"p-1","name":"示例","workdir":{"mode":"linked","path":"projects/demo"}}`。`POST /api/agent/threads` 需要 `Idempotency-Key` 请求头、`agent_id` 和可选的 `project_id`，创建成功返回 201。同一次请求重试沿用原键。消息仍通过 `POST /api/agent/runs` 提交。

`GET /api/workspace/tree` 不带参数时打开个人工作区，传 `thread_id` 时打开对应的项目目录。下钻时使用响应中的虚拟路径。`/api/workspace` 下的 `directory`、`upload`、`file`、`download` 和 `rename` 使用同一权限边界。`GET /api/agent/threads/{thread_id}/workdir` 在目录可用时返回 204，目录不可用时返回 409。

## Sandbox Service

以下配置供独立命令服务测试使用。项目工作区尚未挂入会话容器，聊天中的命令入口关闭。

文件面板和 Agent 文件工具通过 POSIX 目录文件描述符访问 Workspace，请在 Linux、WSL 或 Linux 容器中运行 API 和 Agent Worker。
沙箱服务使用 Redis 6.2 及以上版本的 `GETEX` 读取请求，执行前用 `GETDEL` 领取一次性命令。使用 `execute` 时，另开一个进程消费沙箱命令。
在同一份开发配置中为 Worker 和沙箱服务设置 `SANDBOX_SERVICE_SECRET`，用
`openssl rand -hex 32` 生成，至少 32 个字符。更换密钥后一起重启两个进程。
`SANDBOX_QUEUE_NAME` 默认是 `arq:sandbox`，需与 `ARQ_QUEUE_NAME` 不同。
`SANDBOX_MAX_JOBS` 单独控制命令并发，默认值为 4。

```bash
uv run --no-sync python -m backend.sandbox.main
```

默认使用 Cube。源码部署时，API、Worker、沙箱服务的 `SAVE_DIR` 与 Cube 节点的 `CUBE_HOST_SAVE_DIR`
须指向同一份文件，详见[本机 Cube 部署](../../docker/cube/HOST-DEPLOYMENT.md)。
文件面板与宿主文件工具不依赖沙箱服务。

### Docker 执行后端

本机 Linux Docker Engine 需支持 API v1.45。提前拉取镜像。默认镜像带有 Bash 和 GNU coreutils，自定义镜像也需提供 `/bin/sleep infinity`、`/usr/bin/timeout`、`/bin/bash`、`head` 和 `cat`。

源码启动时为 Agent Worker 和沙箱服务设置 `SANDBOX_PROVIDER=docker`。沙箱服务默认连接 `/var/run/docker.sock`，可通过 `SANDBOX_DOCKER_SOCKET` 指定本机套接字。守护进程默认使用本机 `SAVE_DIR` 绝对路径。如路径不同，设置 `SANDBOX_DOCKER_HOST_SAVE_DIR` 指向同一目录在宿主机上的绝对路径。

Compose 默认使用 Cube。使用支持 `!override` 的 Compose，显式加载 [Docker 覆盖文件](../../docker-compose.sandbox-docker.yml) 切换后端。先在 `.env` 填写共享密钥，再执行以下命令。

```bash
docker pull python:3.13-slim
docker compose -f docker-compose.yml -f docker-compose.sandbox-docker.yml up -d --build api agent-worker task-worker sandbox-service
```

- 生产部署使用 `docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.sandbox-docker.yml up -d --build api agent-worker task-worker sandbox-service`。切换前待原队列任务结束，同一队列只运行一个沙箱服务进程。
- 覆盖文件默认沿用 `CUBE_HOST_SAVE_DIR` 共享目录。`SANDBOX_DOCKER_HOST_SAVE_DIR` 影响独立沙箱和技能目录。项目工作区始终使用上文的 `USER_DATA_DIR`。请提前准备使用到的 `skills` 子目录，Compose 将其只读挂载。自定义 `SANDBOX_DOCKER_IMAGE` 时预先拉取对应镜像。
- 只有沙箱服务连接 Docker 套接字，此权限可控制宿主机的 Docker Engine。请将服务部署在可信执行节点上。命令容器禁网、根文件系统只读，`/tmp` 为临时目录，`/skill` 只读，`/workspace` 的修改跨命令保留。容器使用沙箱服务的 UID 和 GID，请确认共享目录权限。
- 在同一 Run 的两次 `execute` 中，先写入 `/tmp/data.csv`，再读回或复制到 `/workspace/outputs`。下一次 Run 拥有独立的 `/tmp`，仍能读取已经保存的产物。
- Run 提交终态后，Worker 经沙箱队列发出回收通知。遗漏通知时，沙箱服务在启动时和之后每 30 秒巡检一次，核对数据库终态后回收容器。可使用 `docker ps -a --filter label=agent-stack.run_id=<run_id>` 查询对应容器。升级前已有的旧容器可以用 `docker ps -a --filter label=agent-stack.sandbox=command` 单独检查。

本机已准备默认镜像且 Docker Engine 可访问测试临时目录时，可运行下面的实机测试。将 `SANDBOX_TEST_POSTGRES_URL` 设为测试 PostgreSQL 的 SQLAlchemy asyncpg 连接串后，还会运行 Worker 在提交终态后崩溃的测试。该测试在独立的临时 schema 中运行。

```bash
RUN_DOCKER_SANDBOX_TEST=1 uv run --no-sync python -m pytest -q test/integration/services/test_sandbox_docker.py
```

### 从旧版 Compose 升级

服务名从 `worker` 改为 `agent-worker`。切换配置前，先等正在执行的任务结束，
再用旧配置运行 `docker compose stop worker` 和 `docker compose rm worker`，
以免旧容器占用固定名称。若已部署过草稿版的 `sandbox-runner`，按同样方式停止并移除该服务，
将 `SANDBOX_RUNNER_SECRET` 的原值移至 `SANDBOX_SERVICE_SECRET`。生产环境使用对应的
`--env-file` 和 `-f` 参数。上述步骤只处理服务名变更。项目目录与数据库要求见[项目工作区](#项目工作区)。

## Skill 安装与运行验证

已有数据库升级时，先备份并执行 `uv run --no-sync alembic upgrade head`，检查迁移链包含 `0039_skill_installation`。
升级 API、Agent Worker 和 Sandbox Service 时使用相同版本。API 和 Worker 需要共享可写的
`SAVE_DIR/skill-views`。原有的 `SAVE_DIR/skills` 继续保存只读内置包。源码部署和 Compose 均需确保共享盘支持文件锁与目录重命名。
已有 Skill 记录不自动分配给 Agent。请先核对其正文符合包格式，再设置关联。

1. 将下面内容保存为 `SKILL.md`。带附件时上传 ZIP，其中只包含一个技能目录，正文和附件都放在该目录下。
2. 在设置的技能页导入文件，核对正文并选择主智能体或子智能体。确认后刷新页面，检查分配结果。
3. 在主智能体的输入框键入 `@`，选择已分配的技能。发出请求，检查模型读取 `/skill/data-check/SKILL.md` 的工具调用。
4. 停用技能，再在同一会话发送新问题。确认候选和只读文件均已撤下。历史消息可能保留先前的读取结果。

```markdown
---
name: data-check
description: 检查表格列名与缺失值
---
先列出表头，再按列统计缺失值并说明统计口径。
```

上传包最多 8 MiB，解压后最多 8 MiB 和 128 个文件，正文最多 256 KiB。脚本由用户审阅后再决定是否交给沙箱执行。
共享安装需要 `ADMIN_EMAILS` 中的管理员。读取和修改统一通过 [Skill 路由](../../backend/api/router/skill_router.py)。
更新请求把读取到的 `revision` 作为 `expected_revision` 提交，删除使用同名查询参数。收到 409 时重新读取并核对差异。
发布与撤权时序见 [Skill 安装、授权与 Agent 读取](decisions/implemented/2026-12-14-agent-skills.md)。

## 网页搜索

`web_search` 使用 Tavily，读取 `.env` 中的 `TAVILY_API_KEY`，每次返回最多 5 条搜索结果。

## 业务日志

API 和 Worker 的业务日志默认同时输出到控制台和 `logs/s2c-YYYY-MM-DD.log`，例如 `s2c-2026-10-19.log`。文件按进程本地日期每天分开，跨天自动切换，同一天重启后继续追加；使用 UTF-8，包含异常堆栈。日志目录固定为项目根目录下的 `logs/`，自动创建，不受 `SAVE_DIR` 影响。

Compose 将 API 和 Worker 的 `/app/logs` 挂载到项目根目录的 `./logs`，容器重建后日志保留。

```bash
tail -n 200 -f "logs/s2c-$(date +%F).log"
```

## 数据库迁移

已有数据库升级前，先停用旧版 API 和 Worker 并备份。迁移 [0042](../../migrate/versions/0042_session_skills.py) 汇合会话与 Skill 迁移。[0043](../../migrate/versions/0043_peer_agents.py) 原地将关系表重命名为 `agent_session_relation`，旧角色列仅用于降级。[0044](../../migrate/versions/0044_session_tasks.py) 汇合会话与知识任务两条迁移链，保留已部署版本号。已有 0043 或知识库 0040 的实例执行升级后都应只有一个版本 `0044_session_tasks`。运行下方升级命令后再启动相同版本的服务。运行规则见 [Agent 扩展与跨会话协作](decisions/implemented/2026-12-15-agent-extensions.md)。

已有 0039 或 0040 数据库启动新版服务前，先备份数据库并执行下方升级命令。[0040](../../migrate/versions/0040_agent_turn.py) 新增 `agent_turn` 和可空的 `agent_run.turn_id`。[0041](../../migrate/versions/0041_drop_turn_parent.py) 移除 Turn 的父轮次列及对应约束、索引，保留会话分支和 Run 的调用来源。回退至 0040 只恢复旧列的结构，原值无法自动恢复。回退至 0039 会移除轮次和 Run 的轮次绑定。详见 [Session 分支与 Turn 的生命周期](decisions/proposed/2026-12-14-agent-turn.md)。

已有 0038 数据库升级到 [0039](../../migrate/versions/0039_agent_session.py) 时，先停止旧版 API、Worker 和沙箱服务并备份数据库，再执行升级命令。会话表原地改名为 `agent_session`，消息、Run 和委派关系保持原有归属。迁移完成后再启动新版服务。若旧库由 ORM 自动建表且没有 Alembic 版本记录，先核对其实际结构与迁移基线。兼容范围与回滚步骤见 [Agent 会话改名说明](decisions/proposed/2026-12-14-agent-session.md)。

```bash
uv run --no-sync alembic upgrade head
uv run --no-sync alembic downgrade -1
```

## 本地基础设施和服务

本机使用官方 one-click/systemd Cube 节点时，安装、模板和验证步骤见[本机 Cube 部署](../../docker/cube/HOST-DEPLOYMENT.md)。该模式下 API、Worker 和沙箱服务从源码启动，只用下面的 Compose 命令启动业务依赖，不启动根 Compose 中的 Cube 服务。

在 WSL 中进行源码开发时，先只启动依赖服务：

```bash
docker compose up -d postgres redis rustfs milvus neo4j
```

API、Worker 和沙箱服务可以从同机 Ubuntu 的 IDE/终端分别启动。完整主机预检、节点启动、模板构建与 smoke 命令见[CubeSandbox 部署指南](../../docker/cube/README.md)。先填写 Cube 主机地址、三个独立凭据和沙箱服务签名密钥，模板 READY 后填写 `CUBE_TEMPLATE_ID`。Windows 环境可做代码和单测验证，运行 VM 需要 Linux。

```bash
docker compose up -d --build cube-api cube-templatecenter cube-proxy cube-egress-net
# 完成部署指南中的模板构建和 smoke 后启动应用
docker compose up -d --build api agent-worker task-worker sandbox-service
```

RustFS 是默认对象存储，在 `9000`（S3 API）和 `9001`（控制台）开放，数据写入 `/var/lib/agent-stack/volume/rustfs/data/`。应用继续通过 `MINIO_*` 环境变量配置 S3 客户端；Linux bind mount 目录需允许容器用户 UID/GID `10001:10001` 写入，新部署需提前准备目录权限（自定义 `AGENT_STACK_DATA_DIR` 时替换对应路径）：

```bash
sudo mkdir -p /var/lib/agent-stack/volume/rustfs/data
sudo chown 10001:10001 /var/lib/agent-stack/volume/rustfs/data
```

Compose 文件位于仓库根目录 `docker-compose.yml`，镜像构建文件仍在 `docker/`。应用基础设施数据卷默认写入宿主机 `/var/lib/agent-stack/volume/`，Compose 日志写入项目根目录的 `logs/`。通过 `.env`（生产使用 `.env.prod`）中的 `AGENT_STACK_DATA_DIR` 配置宿主机数据路径；有专用数据盘时可设置 `AGENT_STACK_DATA_DIR=/data/agent-stack`。Cube 使用 `/data/cube-stack`、`/data/cubelet` 等宿主机目录，工作文件位于 `CUBE_HOST_SAVE_DIR`。

生产环境使用 `docker-compose.prod.yml` 覆盖配置。先从 `.env.template` 准备未提交的 `.env.prod`，填写生产凭据，至少设置 `POSTGRES_PASSWORD`、`MINIO_ACCESS_KEY`、`MINIO_SECRET_KEY` 以及应用所需的 `JWT_SECRET`、`MODEL_CREDENTIAL_KEY`。运行沙箱服务时还需配置 `SANDBOX_SERVICE_SECRET`，并准备 Cube 节点或使用 [Docker 执行后端](#docker-执行后端)。数据库密码会写入连接 URL，请使用 URL 安全字符。随后运行：

```bash
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

此覆盖文件让 API/Worker 读取 `.env.prod`，沙箱服务只接收 Compose 显式传入的变量。仅将 API 的 `5050` 端口绑定到本机，Cube 控制/调试端口保留 loopback 绑定，计算节点使用 host network，其余基础设施端口关闭。同一主机上的开发和生产配置使用相同容器名与数据目录，因此应选择其中一套运行。

## 后端定向验证

```bash
uv run --no-sync python -m compileall backend/api/router backend/service backend/worker backend/agents backend/extensions backend/database/repositories backend/storage
git diff --check
```

除非已经安装并实际运行对应测试，否则不要报告验证结果。如果 `uv run` 因本地缓存权限受阻，请使用仓库虚拟环境，例如 `.venv/bin/python -m compileall -q <paths>`。

使用 Compose Worker 时，修改后端源码后必须重建镜像，因为 Worker 镜像没有绑定挂载当前工作区。

## 后端测试分层

在仓库根目录运行 `uv sync --locked`，再按验证范围选择[后端测试脚本](../../.github/workflows/scripts/test_backend.sh)的入口。

| 分类 | 验证范围 | 命令 |
| --- | --- | --- |
| [单元测试](../../test/unit/) | 隔离依赖，验证单个函数、类或模块，包括模拟 HTTP 响应的 SSE 协议测试 | `bash .github/workflows/scripts/test_backend.sh unit` |
| [集成测试](../../test/integration/) | 组件协作、SQLite 事务、工作区文件和[真实服务](../../test/integration/services/)。完整运行需要下文的测试环境 | `bash .github/workflows/scripts/test_backend.sh integration` |
| [端到端测试](../../test/e2e/) | 通过已启动的 API 创建会话、提交 Run，跟随排队和 SSE 事件直至完成 | `bash .github/workflows/scripts/test_backend.sh e2e` |

新增用例放到对应目录。需要 Docker、PostgreSQL 或 Redis 的套件放到 `test/integration/services/`。[共用代码](../../test/support/)存放测试夹具和辅助客户端。

E2E 使用测试账号和已启用的模型，可能发生真实模型调用。运行前设置 `AGENT_STACK_SMOKE_TOKEN` 和 `AGENT_STACK_SMOKE_MODEL_SPEC`（格式为 `provider_id:model_id`）。`AGENT_STACK_SMOKE_BASE_URL` 默认为 `http://127.0.0.1:5050`。显式运行 `e2e` 时缺少凭据或用例被跳过，脚本会报错。

## CI 等价检查

[CI 工作流](../../.github/workflows/ci.yml) 在所有 Pull Request、向 `main` 推送、手动触发和每周一北京时间 04:17 运行。四个任务并行执行。

| 任务 | 验证范围 |
| --- | --- |
| Backend Quality | 锁文件、Python 编译、Ruff、补丁空白检查。格式检查覆盖 Sandbox 和 Workspace，类型检查还覆盖 Worker 租约。 |
| Backend Tests | 运行单元测试和本地集成测试，统计离线行覆盖率。仅检查 E2E 能否被 pytest 收集，不调用真实模型。 |
| Sandbox Integration | 真实 Docker、PostgreSQL、Redis 和 ARQ。验证 Run 结构迁移、派发、取消、容器复用、终态通知与崩溃巡检。任一测试跳过时检查失败。 |
| Frontend | ESLint、规则测试、Vitest、TypeScript 和 Vite 构建。 |

在仓库根目录安装锁定的依赖并运行离线测试。

```bash
uv sync --locked
bash .github/workflows/scripts/test_backend.sh offline
```

[后端测试脚本](../../.github/workflows/scripts/test_backend.sh) 在离线阶段运行知识库用例，服务集成阶段使用 PostgreSQL 验证领取、发布和清理。真实模型冒烟测试需要单独提供测试账号和模型配置。

在隔离的测试环境完成数据库升级，使用同一版本的 API 和 Agent Worker，设置 `ENABLE_RUN_QUEUE=true` 并接入相同的 PostgreSQL 和 Redis。在服务端启用支持工具调用的聊天模型。以下[协作冒烟测试](../../test/e2e/test_leader_agent_stream.py)会创建会话、保留消息，并产生真实模型用量。

```bash
uv run --no-sync python -m test.e2e.test_leader_agent_stream --collaboration \
  --base-url http://127.0.0.1:5050 --model-spec 'provider_id:model_id'
```

将模型标识换成已启用的配置。地址使用 API 服务根地址，跨主机连接使用 HTTPS。默认入口为 `LeaderAgent`，可用 `--agent-id` 指定其他已启用的公开 Agent。按提示在终端输入测试账号登录返回的短期 `access_token`，省略 `Bearer` 前缀。自动化测试可通过密钥管理服务注入 `AGENT_STACK_SMOKE_TOKEN`。

脚本跟随 SSE 至 Run 结束，再读取会话历史，核对独立会话、两次不同的 Turn 和 Run、第一轮查询以及两轮等待结果。真实模型可能偏离指定步骤。需要排查时保留测试版本、运行 ID 和脱敏后的错误摘要。

`services` 只运行 `test/integration/services/`，与 `offline` 分工，避免重复运行本地集成测试。在 Linux 上准备独立的 PostgreSQL 测试库、Redis 测试实例和可访问临时目录的本机 Docker Engine。下面的连接串使用示例凭据和端口。

```bash
docker pull python:3.13-slim
export SANDBOX_TEST_POSTGRES_URL='postgresql+asyncpg://postgres:sandbox-test@127.0.0.1:5432/postgres'
export SANDBOX_TEST_REDIS_URL='redis://127.0.0.1:6379/0'
bash .github/workflows/scripts/test_backend.sh services
```

前端检查在 `frontend/` 下运行。

```bash
cd frontend
npm ci
npm run lint
npm run test:lint
npm test
npm run build
```
