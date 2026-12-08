# 开发指南

本文档集中记录本地开发、服务启动、数据库迁移、生产部署和定向验证命令。

## 后端 API

```bash
uv sync
python server/main.py
```

## ARQ Worker

```bash
uv run --no-sync python -m server.worker.worker_main
```

本地和 Docker Compose 使用同一个 [Python 启动入口](../../server/worker/worker_main.py)，
由入口初始化 ARQ 日志并启动 [ArqWorker](../../server/worker/app.py)。Worker 从待启动
job 中跳过本进程仍在执行的任务，其余任务继续使用 ARQ 的 Redis 抢占与并发控制。
VS Code 调试配置的 `module` 使用 `server.worker.worker_main`。

## Sandbox Service

文件面板和 Agent 文件工具通过 POSIX 目录文件描述符访问 Workspace，请在 Linux、WSL 或 Linux 容器中运行 API 和 Agent Worker。
沙箱服务使用 Redis 6.2 及以上版本的 `GETEX` 读取请求，执行前用 `GETDEL` 领取一次性命令。使用 `execute` 时，另开一个进程消费沙箱命令。
在同一份开发配置中为 Worker 和沙箱服务设置 `SANDBOX_SERVICE_SECRET`，用
`openssl rand -hex 32` 生成，至少 32 个字符。更换密钥后一起重启两个进程。
`SANDBOX_QUEUE_NAME` 默认是 `arq:sandbox`，需与 `ARQ_QUEUE_NAME` 不同。
`SANDBOX_MAX_JOBS` 单独控制命令并发，默认值为 4。

```bash
uv run --no-sync python -m server.sandbox.main
```

源码部署时，API、Worker、沙箱服务的 `SAVE_DIR` 与 Cube 节点的 `CUBE_HOST_SAVE_DIR`
须指向同一份文件，详见[本机 Cube 部署](../../docker/cube/HOST-DEPLOYMENT.md)。
验证时先停用沙箱服务，确认仍能上传、预览和下载工作区文件。启动沙箱服务后，
在对话中批准执行 `pwd && printf sandbox-ok > /workspace/outputs/sandbox-check.txt`，
确认命令返回 `/workspace`，且文件面板能读到 `sandbox-ok`。

### 从旧版 Compose 升级

服务名从 `worker` 改为 `agent-worker`。切换配置前，先等正在执行的任务结束，
再用旧配置运行 `docker compose stop worker` 和 `docker compose rm worker`，
以免旧容器占用固定名称。若已部署过草稿版的 `sandbox-runner`，按同样方式停止并移除该服务，
将 `SANDBOX_RUNNER_SECRET` 的原值移至 `SANDBOX_SERVICE_SECRET`。生产环境使用对应的
`--env-file` 和 `-f` 参数。升级无需清空数据卷或迁移工作区文件。

## 网页搜索

`web_search` 使用 Tavily，读取 `.env` 中的 `TAVILY_API_KEY`，每次返回最多 5 条搜索结果。

## 业务日志

API 和 Worker 的业务日志默认同时输出到控制台和 `logs/s2c-YYYY-MM-DD.log`，例如 `s2c-2026-10-19.log`。文件按进程本地日期每天分开，跨天自动切换，同一天重启后继续追加；使用 UTF-8，包含异常堆栈。日志目录固定为项目根目录下的 `logs/`，自动创建，不受 `SAVE_DIR` 影响。

Compose 将 API 和 Worker 的 `/app/logs` 挂载到项目根目录的 `./logs`，容器重建后日志保留。

```bash
tail -n 200 -f "logs/s2c-$(date +%F).log"
```

## 数据库迁移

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
docker compose up -d --build api agent-worker sandbox-service
```

RustFS 是默认对象存储，在 `9000`（S3 API）和 `9001`（控制台）开放，数据写入 `/var/lib/agent-stack/volume/rustfs/data/`。应用继续通过 `MINIO_*` 环境变量配置 S3 客户端；Linux bind mount 目录需允许容器用户 UID/GID `10001:10001` 写入，新部署需提前准备目录权限（自定义 `AGENT_STACK_DATA_DIR` 时替换对应路径）：

```bash
sudo mkdir -p /var/lib/agent-stack/volume/rustfs/data
sudo chown 10001:10001 /var/lib/agent-stack/volume/rustfs/data
```

Compose 文件位于仓库根目录 `docker-compose.yml`，镜像构建文件仍在 `docker/`。应用基础设施数据卷默认写入宿主机 `/var/lib/agent-stack/volume/`，Compose 日志写入项目根目录的 `logs/`。通过 `.env`（生产使用 `.env.prod`）中的 `AGENT_STACK_DATA_DIR` 配置宿主机数据路径；有专用数据盘时可设置 `AGENT_STACK_DATA_DIR=/data/agent-stack`。Cube 使用 `/data/cube-stack`、`/data/cubelet` 等宿主机目录，工作文件位于 `CUBE_HOST_SAVE_DIR`。

生产环境使用 `docker-compose.prod.yml` 覆盖配置。先从 `.env.template` 准备未提交的 `.env.prod`，填写生产凭据，至少设置 `POSTGRES_PASSWORD`、`MINIO_ACCESS_KEY`、`MINIO_SECRET_KEY` 以及应用所需的 `JWT_SECRET`、`MODEL_CREDENTIAL_KEY`。启动完整服务时还需配置 Cube 节点和 `SANDBOX_SERVICE_SECRET`。数据库密码会写入连接 URL，请使用 URL 安全字符。随后运行：

```bash
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

此覆盖文件让 API/Worker 读取 `.env.prod`，沙箱服务只接收 Compose 显式传入的变量。仅将 API 的 `5050` 端口绑定到本机，Cube 控制/调试端口保留 loopback 绑定，计算节点使用 host network，其余基础设施端口关闭。同一主机上的开发和生产配置使用相同容器名与数据目录，因此应选择其中一套运行。

## 后端定向验证

```bash
uv run --no-sync python -m compileall server/router server/service server/worker src/agents src/database/repositories src/storage
git diff --check
```

除非已经安装并实际运行对应测试，否则不要报告验证结果。如果 `uv run` 因本地缓存权限受阻，请使用仓库虚拟环境，例如 `.venv/bin/python -m compileall -q <paths>`。

使用 Compose Worker 时，修改后端源码后必须重建镜像，因为 Worker 镜像没有绑定挂载当前工作区。

## CI 等价检查

GitHub Actions 对 `main` 的 Pull Request 和 push 执行以下核心检查：

```bash
uv sync --frozen --no-dev
uv run --no-sync python -m compileall -q server src
uv run --no-sync ruff check server src .github/workflows/scripts/check_repository.py test/test_repository_guards.py test/test_chunker_invariants.py test/test_chunker_outline.py
uv run --no-sync python -m unittest discover -s test -p test_repository_guards.py
uv run --no-sync python -m unittest discover -s test -p test_entity_schema_boundaries.py
uv run --no-sync python -m unittest discover -s test -p test_chunker_invariants.py
uv run --no-sync python -m unittest discover -s test -p test_chunker_outline.py

cd web
npm ci
npm run lint
npm run test:lint
npm test
npm run build
cd ..
git diff --check
```

具体检查以 [CI 工作流](../../.github/workflows/ci.yml) 为准。以上包括源码检查、组件回归、前端测试与构建；数据库并发、外部服务与部署行为需要单独验证。
