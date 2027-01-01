# 开发指南

本文档集中记录本地开发、服务启动、数据库迁移、生产部署和定向验证命令。

## 后端 API

先启动 PostgreSQL 和 Redis。API 与 Agent Worker 连接同一业务库和 Redis 实例，使用相同的 `ARQ_QUEUE_NAME`。源码部署默认连接 `redis://localhost:6379/0`，使用其他实例时请在两端设置 `REDIS_URL`。

以下命令用于源码部署的空库或已切换的库，旧库先按[数据库迁移](#数据库迁移)核对。

```bash
uv sync
uv run --no-sync python -m backend.bootstrap.app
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

API、Agent Worker 和独立任务进程使用同一版本，启动时核对业务库版本。部署时由 [app-init](../../backend/bootstrap/app.py) 统一准备 LangGraph 的 Store、检查点和固定 Agent。

管理员可在“设置 → 通用 → 会话协作”调整最大深度和每棵树的并发上限。保存后，新建子会话和下一次任务认领会读取最新设置，无需重启。恢复部署默认值时，API 和 Worker 分别读取启动时加载的 `MAX_COOPERATION_DEPTH` 和 `MAX_COOPERATION_CONCURRENCY`，请保持两端一致。详见[协作限制和模型上下文](decisions/implemented/2026-12-23-session-cooperation.md#协作限制和模型上下文)。

在 Worker 所在容器内运行 `python -m backend.worker.health`，退出码 0 表示当前主机和队列在最近 90 秒内完成过整轮巡检。失效时按日志中的 `phase` 分阶段检查数据库、Redis、沙箱服务和等待点。清理长期不结束时，先查沙箱服务日志和容器状态，避免手工清空标记导致旧容器与新执行并存。

重启后，`queued` 输入仍需等待会话可派发，未认领的 `pending` 按原 ID 补投。已运行的任务按租约处理。遇到 `LeaseExpired` 或 `WorkerShutdownError` 先核对工具产生的外部结果再决定是否重新提交。详见[故障收尾与重启恢复](decisions/implemented/2026-12-24-run-recovery.md)。

## 知识任务和定时计划

升级前先暂停知识库写入，等待在途任务结束，再停止旧 Worker。恢复备份时同步核对对象存储和索引代次。

完成[数据库迁移](#数据库迁移)后再启动新版 API、Agent Worker 和独立任务进程。Compose 内访问自带 RustFS 时，开发环境使用 `MINIO_ENDPOINT=rustfs:9000`。API 和任务进程必须指向同一个数据库和对象存储。

```bash
uv run --no-sync python -m backend.worker.task_worker
```

- 上传到 `POST /api/knowledge/bases/{kb_id}/files` 后保存响应的 `task_id`。表单传入 `auto_parse=false` 可只保存原文件。默认解析完成后需要显式确认入库。
- 以下路径相对 `/api/knowledge/bases/{kb_id}`。向 `files/{file_id}/parse`、`files/{file_id}/index` 或 `files/{file_id}/extract` 提交 POST 请求时，返回 202 和任务详情。向 `tasks/pending/parse` 或 `tasks/pending/index` 提交 POST 请求可处理登记时未被占用的待办。具体复用条件见[任务与发布边界](decisions/implemented/2026-12-14-knowledge-publication.md)。
- 从 `GET files/{file_id}/markdown` 取得 `revision`。编辑时向同一路径 PUT 提交 `markdown` 和 `expected_revision`。从原文件重新生成时向 `POST files/{file_id}/reparse` 提交 `expected_revision`。仅允许状态为 `parsed` 或 `indexed` 且无活动任务的文件。收到 409 后重新读取文档和任务状态。成功后需重新入库。
- 从 `GET /settings` 读取集合能力、模型和 `settings_revision`。保存时带回同名修订，409 表示需要重新读取配置。新集合启用文本匹配。旧集合缺少相应索引时，改用支持的条件或另行迁移集合。查询不会触发迁移。
- 向 `POST /search` 提交 `{"query":"GX-17","limit":8,"options":{"search_mode":"hybrid","required_terms":"采购","excluded_terms":"草案","rerank":false}}` 可单次测试混合检索。向量和 BM25 默认权重分别为 0.7 和 0.3。切换为 `keyword` 可跳过查询嵌入。测试选项不写入库配置。
- 已发布旧分块缺少行号时，引用可打开文件。新分块在入库时记录行号，正文修订或代次变化后请重新检索。抽取图谱会对每个分块调用模型，长文件请先核对配额和任务超时。详见[检索与引用规则](decisions/implemented/2026-12-21-knowledge-retrieval.md)。
- 创建或更新会话时用 `config_snapshot` 指定默认配置，例如 `{"config_snapshot":{"model_spec":"provider:model","skills":["report"],"preload_skills":[]}}`。单条消息的 `options` 只影响本次输入。发布时应一并升级前端、API 和 Worker，先备份再执行[配置快照迁移](decisions/implemented/2026-11-27-request-model-config.md)。
- 使用内置 `knowledge_search` 时，在 `POST /api/v1/agents/sessions`（创建时需提供 `Idempotency-Key` 请求头）或 `POST /api/v1/agents/sessions/{session_id}` 的 `metadata.knowledge_base_ids` 中传入所选个人库 ID 数组。更新时保留其他会话元数据，清空数组可撤销选择。
- `GET /api/tasks?operation=parse&status=running` 列出当前用户的解析任务，可按知识库过滤和分页。可选参数 `q` 按任务 ID、知识库 ID 或库名搜索。用 `GET /api/tasks/summary` 按相同的知识库、操作类型与搜索条件读取各状态的任务总数。用 `GET /api/tasks/{task_id}` 轮询进度。单文件查看 `stage`，批次查看 `completed`、`total` 和 `failed`，其中已处理数包含失败项。逐项错误位于 `results`。通过 `POST /api/tasks/{task_id}/cancel` 申请取消，通过 `POST /api/tasks/{task_id}/retry` 重试解析并获取新任务 ID。
- 任务进程每次执行一个任务，可增加副本。单次超时由 `TASK_TIMEOUT_SECONDS` 控制，默认 3600 秒。进程意外中止后，租约到期的解析和入库任务可由其他进程接管。同一进程也处理外部存储清理，连续失败时检查 `knowledge_cleanup` 的错误信息和下次重试时间。
- 在侧栏“定时任务”或 `/schedules` 管理本人计划。触发来源和重试规则见[定时任务管理](decisions/implemented/2026-12-27-schedule-management.md)。
- 通过 `POST /api/scheduled-tasks` 给已有会话安排消息。传入 `thread_id`、`query` 和带时区的未来 `start_at`，如 `2027-01-01T09:00:00+08:00`。省略 `interval_minutes` 时执行一次，传入 `1440` 时每隔 24 小时触发。省略 `model_spec` 时沿用触发时会话的模型。固定间隔按实际经过时间计算。
- `GET /api/scheduled-tasks` 查看计划，向 `/api/scheduled-tasks/{schedule_id}` 发起 GET、PATCH 或 DELETE，分别查看详情、修改配置或删除。PATCH 可切换 `enabled`、修改指令、名称、模型和执行时间或间隔。向 `/api/scheduled-tasks/{schedule_id}/run-now` 发起 POST 可手动触发，需传 UUID 格式的 `Idempotency-Key` 请求头。根据计划的 `thread_id` 和 `last_request_id` 访问 `GET /api/v1/agents/sessions/{session_id}/inputs/{input_id}` 查看执行结果。调度器空闲时每 5 秒检查一次。
- `GET /api/scheduled-tasks/{schedule_id}/occurrences` 按原定时刻倒序查询自己的计划，可按 `limit` 和 `offset` 分页。`submitted` 表示输入已提交，可用 `request_id` 和 `turn_id` 继续查询。停机错过的周期合并触发一次，上一轮尚未结束时本次记为 `skipped`。停用会取消未提交的触发，删除计划会删除触发历史。

将 `TASK_TEST_POSTGRES_URL` 指向允许创建临时 schema 的独立测试库，使用 SQLAlchemy asyncpg 连接串。以下命令运行[任务中心与文档发布测试](../../test/integration/services)、定时计划和存储适配测试。

```bash
uv run --no-sync python -m pytest -q test/integration/services test/unit/task/test_agent_schedule.py test/unit/knowledge test/integration/knowledge
```

## 知识库工作台验证

先备份并排空旧写任务，按[数据库迁移](#数据库迁移)升级，让 API 和任务进程使用相同版本。
站点管理员在“设置 → 部门管理”维护成员与部门授权。
独立知识角色仍由可信数据库管理通道维护。无记录默认 `user`。工作台要求有效角色为 `admin` 或 `superadmin`，再按库校验读取或管理权限。
默认部门、停用引用与授权范围见[部门授权决策](decisions/implemented/2026-12-27-departments.md)。
`GET /api/knowledge/knowledge-bases/accessible` 对已登录成员返回授权库简表。

1. 向 `POST /api/knowledge/knowledge-bases` 提交库名和已启用的 `embedding_model_spec`。使用显式 `share_config` 开放读取或管理范围。
2. 向 `POST /api/knowledge/files/upload?kb_id={kb_id}` 上传 `file`。以返回的 `stage_id` 作为下步的条目。暂存标识只可由上传者领取。
3. 向 `POST /api/knowledge/knowledge-bases/{kb_id}/documents` 提交
   `{"items":["<stage_id>"],"import_id":"example-1","params":{"source_path":"手册/说明.md","chunk_preset_id":"general","auto_index":true}}`。
   同一意图重放沿用原回执。仅登记使用 `/documents/add`。
4. 通过同库的 `GET /jobs/{job_id}` 查看阶段和失败项。共享管理员可用 `POST /jobs/{job_id}/cancel` 取消任务，用 `POST /jobs/{job_id}/retry` 重试失败或取消的解析任务。使用 `GET /documents/{doc_id}/content` 核对正文和行号。
   `POST /query-test` 的 `meta` 只影响当次检索。图谱先用 `POST /graph-build/config` 配置 `extractor_options.model_spec`，
   再调用 `POST /graph-build/index`，完成后用 `use_graph_retrieval` 检查融合来源。
5. 在 `/api/evaluation/knowledge-bases/{kb_id}` 下上传 `datasets/upload` 或提交 `datasets/generate`，
   再用 `POST /runs` 提交数据集标识和检索参数，按运行标识读取逐题结果。

URL 导入读取逗号分隔的 `KNOWLEDGE_URL_WHITELIST`。外部库凭据使用 `MODEL_CREDENTIAL_KEY` 加密。
Office 预览需要 LibreOffice。RapidOCR 使用锁文件中的 ONNX 模型包。其他引擎按需配置
`MINERU_SERVER_URL`、`MINERU_API_KEY`、`DEEPSEEK_OCR_API_KEY` 或 `PADDLEOCR_API_TOKEN`，
具体服务地址与密钥见[解析适配](../../backend/services/knowledge_service/parsing/hosted.py)。

### 可重复验证

将 `TASK_TEST_POSTGRES_URL` 指向允许创建独立 schema 的测试实例。存储验证仅接受本机地址，
创建随机桶、图标识和集合并在测试结束时清理。工作台的接口到存储测试使用固定模型响应。
路由测试使用本地契约清单，核对 67 个方法和路径是否出现在本项目的 OpenAPI 中。

在隔离容器内运行存储测试时，可用[临时 Milvus](../../test/support/compose.milvus.yml)。
在仓库根目录执行以下命令，独立的 etcd 会先启动。数据保存在内存中，停止容器后丢弃。

```bash
milvus_test=(docker compose -p "knowledge-test-$$" -f test/support/compose.milvus.yml)
"${milvus_test[@]}" up -d --wait
milvus_id=$("${milvus_test[@]}" ps -q milvus)
```

这组服务不映射宿主机端口。运行测试容器时给 `docker run` 加上
`--network "container:$milvus_id" -e MILVUS_URI=http://127.0.0.1:19530 -e MILVUS_DB_NAME=default`。
按需让临时 Neo4j、RustFS 和模型容器共享同一网络。测试结束后先移除这些容器，再执行
`"${milvus_test[@]}" down`，Compose 会先停止 Milvus，再停止 etcd。

[语义分块、实体检索、RAPTOR 聚类、问答和图谱抽取测试](../../test/integration/services/test_knowledge_storage.py)分别使用本机兼容 OpenAI 的向量接口和聊天接口。
图谱抽取用同一聊天模型检查结构化输出和 JSON 文本回退，接口需支持 `json_schema` 和 `json_object`。
使用已启动的 Ollama 时，按需下载模型并在运行存储测试前设置对应的环境变量。未配置某个接口时，其余测试仍可独立运行。

| 场景 | 下载默认模型 | 设置本机接口 | 指定其他模型 |
| --- | --- | --- | --- |
| 语义分块、实体检索、RAPTOR 聚类 | `ollama pull all-minilm:22m` | `export KNOWLEDGE_TEST_EMBEDDING_URL=http://127.0.0.1:11434/v1/embeddings` | `KNOWLEDGE_TEST_EMBEDDING_MODEL` |
| 问答引用、图谱抽取 | `ollama pull qwen2.5:0.5b` | `export KNOWLEDGE_TEST_CHAT_URL=http://127.0.0.1:11434/v1` | `KNOWLEDGE_TEST_CHAT_MODEL` |

```bash
uv sync --locked
uv run --no-sync alembic heads
uv run --no-sync python -m pytest -q test/unit/knowledge test/integration/knowledge test/unit/test_entity_schema_boundaries.py
: "${TASK_TEST_POSTGRES_URL:?请指定独立测试数据库}"
uv run --no-sync python -m pytest -q test/integration/knowledge/test_knowledge_workspace.py test/integration/services/test_knowledge_workbench.py test/integration/services/test_knowledge_publication.py -k 'not agent and not resuming and not tool and not selected_for_run'
RUN_KNOWLEDGE_OCR_TEST=1 uv run --no-sync python -m pytest -q test/unit/knowledge/test_knowledge_workbench.py::test_rapidocr_onnx
RUN_KNOWLEDGE_STORAGE_TEST=1 uv run --no-sync python -m pytest -q test/integration/services/test_knowledge_storage.py test/integration/services/test_knowledge_workbench.py::WorkbenchTests::test_local_storage_roundtrip
```

### 已复现故障与回归入口

| 现象 | 定位依据和修复 | 验证用例 |
| --- | --- | --- |
| 上传后返回响应触发 `MissingGreenlet` | 堆栈指向 `serialize_knowledge_file` 读取 `updated_at`。首次 flush 后再写处理参数和摘要会追加 UPDATE，导致自动更新时间过期。两个字段随 INSERT 写入。 | `test_same_file_name_and_concurrent_moves` |
| Dify 构造缺少 `work_dir` | 工厂创建只读连接器时仍使用原执行器构造签名。连接器改为无状态，配置在请求内解密。 | `test_external_connector_and_redaction` |
| RapidOCR 无法选择 PP-OCRv6 | 检查 `OCRVersion` 与 `ModelType` 枚举，3.8.1 缺少模型所需的值。锁定 3.9.2，用合成文字图跑真实识别。 | `test_rapidocr_onnx` |
| 清图结束后仍有两块抽取结果 | 日志显示租约丢失。清图先设置 `indexed` 触发自动刷新，最后一次 `TaskLease.file` 仍要求 `extracting`。把状态切换移到最终租约检查之后，与任务结果同事务提交。 | `test_graph_resume_and_fusion` |
| 实体分层检查失败 | AST 检查禁止在 API 实体内定义命令式校验器。分块参数改用 TypedDict 和 Field 范围约束。 | `test_entity_schema_boundaries.py` |
| SQLite 取消和重试报缺少身份表 | 任务可见性查询增加身份判断，测试库只创建显式列出的表。将 `KnowledgeIdentity` 加入建表列表。 | `test_knowledge_workspace.py` |

## Sandbox Service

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
验证时先停用沙箱服务，确认仍能上传、预览和下载工作区文件。启动沙箱服务后，
在对话中批准执行 `pwd && printf sandbox-ok > /workspace/outputs/sandbox-check.txt`，
确认命令返回 `/workspace`，且文件面板能读到 `sandbox-ok`。

### Docker 执行后端

本机 Linux Docker Engine 需支持 API v1.45。提前拉取镜像。默认镜像为 `python:3.13-slim`。自定义镜像需要 `/bin/sleep infinity`、`/bin/bash`、可用的 `python3 -I` 和 Linux `/proc`。命令监督脚本依赖标准库的 `os.waitid` 和 `os.killpg`。

源码启动时为 API、Agent Worker 和沙箱服务设置 `SANDBOX_PROVIDER=docker`。沙箱服务默认连接 `/var/run/docker.sock`，可通过 `SANDBOX_DOCKER_SOCKET` 指定本机套接字。守护进程默认使用本机 `SAVE_DIR` 绝对路径。如路径不同，设置 `SANDBOX_DOCKER_HOST_SAVE_DIR` 指向同一目录在宿主机上的绝对路径。

Compose 默认使用 Cube。使用支持 `!override` 的 Compose，显式加载 [Docker 覆盖文件](../../docker-compose.sandbox-docker.yml) 切换后端。先在 `.env` 填写共享密钥，完成[数据库迁移](#数据库迁移)，再执行以下命令。

```bash
docker pull python:3.13-slim
docker compose -f docker-compose.yml -f docker-compose.sandbox-docker.yml up -d --build api agent-worker task-worker sandbox-service
```

- 生产部署使用 `docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.sandbox-docker.yml up -d --build api agent-worker task-worker sandbox-service`。切换前待原队列任务结束，同一队列只运行一个沙箱服务进程。
- 覆盖文件默认沿用 `CUBE_HOST_SAVE_DIR` 共享目录。配置 `SANDBOX_DOCKER_HOST_SAVE_DIR` 时三个应用进程一起切换目录。保持原路径可直接使用已有文件。请提前准备使用到的 `skills` 子目录，Compose 将其只读挂载。自定义 `SANDBOX_DOCKER_IMAGE` 时预先拉取对应镜像。
- 只有沙箱服务连接 Docker 套接字，此权限可控制宿主机的 Docker Engine。请将服务部署在可信执行节点上。命令容器禁网、根文件系统只读，`/tmp` 为临时目录，`/skill` 只读，`/workspace` 的修改跨命令保留。容器使用沙箱服务的 UID 和 GID，请确认共享目录权限。
- `SANDBOX_CONTAINER_MAX_CONTAINERS` 默认 32，统计此 Docker Engine 上带有本服务标签且尚未回收的容器。达到上限后仍可复用已有容器。`SANDBOX_CONTAINER_MAX_EXECS` 默认 8，限制单个容器的活动命令，包含取消尚未确认的命令。
- `SANDBOX_MAX_JOBS` 限制每个沙箱服务进程同时处理的作业数。Docker Compose 覆盖文件未收到该值时使用 8，源码和 `.env.template` 默认 4。要在同一进程同时跑 8 条命令，请显式设为 8，并给其他 Run 和回收作业预留所需余量。
- 同一用户的多个 Run 和同一 Run 的多条命令均可并行。`/workspace` 仍由同一用户共享。同一 Run 还共享 `/tmp`。请为并行任务选择不同的产物路径，同一文件的写入由调用方排序。
- 在同一 Run 的两次 `execute` 中，先写入 `/tmp/data.csv`，再读回或复制到 `/workspace/outputs`。下一次 Run 拥有独立的 `/tmp`，仍能读取已经保存的产物。
- 沙箱页的“Docker 实例”只展示当前用户有权访问的执行。可以逐条查看命令编号和回收期限，点击“取消命令”只停止对应的进程组。显示“取消中”时仍占用名额。每条命令启动独立的 shell，退出时会清理同进程组的后台进程，主动脱离进程组的进程由容器回收兜底。重建仅限空闲实例，确认后异步删除此容器，下一次命令按需创建新实例。`/tmp` 和后台进程随原容器清除。在所属会话取消整个 Run 会停止该 Run 的全部命令。
- 沙箱服务启动时和每轮间隔 2 秒检查登记表。单条命令取消、断流或到期时只清理这条命令。Run 结束、租约失效或请求重建时才回收整个实例。长时间停在“回收中”时，检查沙箱服务、数据库和 Docker Engine 连通性，核对容器名称、执行标签和 ID。不要手工删除登记或清理标记。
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
`--env-file` 和 `-f` 参数。升级无需清空数据卷或迁移工作区文件。

## 视觉 MCP

[接入外部视觉 MCP](vision-mcp.md)说明如何通过公共 MCP 目录调用已部署的服务、安装 Skill 并验证工作区文件交付。

## Skill 安装与运行验证

升级数据库时按[数据库迁移](#数据库迁移)备份，并保留工作区和技能包。
历史版本从首次手动发版开始记录。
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
共享安装需要 `ADMIN_EMAILS` 中的管理员。读取和修改统一通过 [Skill 路由](../../backend/api/router/extensions/skills.py)。
更新请求把读取到的 `revision` 作为 `expected_revision` 提交，删除使用同名查询参数。收到 409 时重新读取并核对差异。
发布与撤权时序见 [Skill 安装、授权与 Agent 读取](decisions/implemented/2026-12-14-agent-skills.md)。

## 网页搜索

管理员在「设置 → 网页检索」分别选择搜索与正文抓取服务。自动选择按 Tavily、DeepSeek、豆包 Custom 的顺序使用首个已配置且支持该操作的服务。豆包仅支持搜索。`web_search` 默认返回 5 条结果，`web_fetch` 读取公开网页正文。测试会向供应商发出请求并消耗额度，草稿不会保存。

API 与 Agent Worker 使用相同的 `MODEL_CREDENTIAL_KEY` 和部署配置。设置页保存的密钥优先，清除后读取对应的 `TAVILY_API_KEY`、`DEEPSEEK_API_KEY` 或 `DOUBAO_SEARCH_API_KEY`。部署变量变化需重启相应进程。详见[网页搜索与正文抓取](decisions/implemented/2026-12-27-web-search.md)。

## 业务日志

API 和 Worker 的业务日志默认同时输出到控制台和 `logs/s2c-YYYY-MM-DD.log`。文件按进程本地日期每天分开，跨天自动切换，同一天重启后继续追加。日志目录默认为项目根目录下的 `logs/`，自动创建，不受 `SAVE_DIR` 影响。源码运行时可在进程启动前将 `AGENT_STACK_LOG_DIR` 指向持久目录。业务日志包含异常堆栈，限定访问范围后再归档。

Compose 将 API 和 Worker 的 `/app/logs` 挂载到项目根目录的 `./logs`，容器重建后日志保留。

```bash
tail -n 200 -f "${AGENT_STACK_LOG_DIR:-logs}/s2c-$(date +%F).log"
```

按 `run_id` 和 `tool_call_id` 关联 Worker 日志。`agent.tool` 记录工具事件和耗时，`awaiting_terminal` 表示还需结合运行终态判断中断或失败。`agent.command` 记录命令非零退出码，工具消息成功也可能伴随命令失败。`agent.image_mcp` 标明图片处理失败的阶段。

## 数据库迁移

[业务库基线](../../migrate/versions/0001_initial.py)从空 PostgreSQL 数据库开始。API、Agent Worker 和任务进程在启动时核对版本，发现版本缺失或不匹配就停止启动。
已有库升级前停止接收新任务，等待运行中的任务与容器清理完成，停止旧 API、Worker 和沙箱服务，备份数据库、工作区、对象存储和加密配置。保留可恢复的旧代码和镜像。

[0002_agent_input](../../migrate/versions/0002_agent_input.py) 将原请求表迁为独立输入表，回填正文、图片和附件标识，清理未消费的占位消息。升级会重写输入数据，需预留磁盘空间。回退时恢复升级前备份和旧版服务。

[0003_retire_agent_presets](../../migrate/versions/0003_retire_agent_presets.py) 只移除未改动、无关联的引用校验和图像处理预设。管理员配置和历史绑定保留，具体条件见[内置角色范围](decisions/implemented/2026-12-30-agent-presets.md)。

[0005_tool_execution](../../migrate/versions/0005_tool_execution.py) 将工具声明补入模型消息，保留工具审计中的输出并删除 `tool_call` 表。旧表的结果可能已经被同号调用覆盖，无法据此还原未审计的结果。升级前在业务库执行以下只读检查，确认同一 Run 内没有重复工具执行键。

```sql
SELECT agent_run_id, operation_id, count(*) AS copies
FROM message
WHERE role = 'tool' AND agent_run_id IS NOT NULL AND operation_id IS NOT NULL
GROUP BY agent_run_id, operation_id
HAVING count(*) > 1;
```

有结果时先核对执行记录和备份，切勿按时间或编号直接删除。重复键会阻止升级。迁移会建立索引并重写相关消息，需预留磁盘空间和停写时间。所有进程统一升级，回退需恢复备份和旧版服务。详细取舍见[工具执行归属](decisions/implemented/2026-12-31-tool-execution.md)。

[0006_tool_declaration](../../migrate/versions/0006_tool_declaration.py) 在工具唯一索引中加入来源模型消息。已处于 0005 的库直接升级，不重写已有消息。不同声明在同一 Run 复用编号后，上述查询会返回合法记录，此时降级到 0005 将因旧索引冲突而失败。保留这些记录，回退时恢复升级前备份和旧版服务。

### 空库和已切换的数据库

**Compose 部署**时，`docker compose up` 启动 API、Agent Worker、任务进程或沙箱服务会自动带起一次性服务 `app-init`。它等待 PostgreSQL 健康，执行 Alembic 升级和 LangGraph 初始化，核对两个连接下的必需表，再补齐内置供应商和固定 Agent。成功时 `docker compose ps -a app-init` 显示退出码 0。部署时使用 `up`，单独重启容器或使用 `--no-deps` 会跳过依赖编排。

**源码部署**时，在仓库根目录确认 `DATABASE_URL` 和 `LANGGRAPH_DATABASE_URL` 分别指向业务库和 LangGraph 库。两者可以指向同一个 PostgreSQL 数据库。运行以下命令后再启动同版本的各进程。

```bash
uv run --no-sync python -m backend.bootstrap.app
uv run --no-sync alembic current --check-heads
```

初始化失败会阻止依赖服务启动。通过 `docker compose logs app-init` 或源码命令的错误输出定位失败阶段。若版本一致却缺表，先核对连接地址和备份，恢复缺失的数据及表结构，再重跑部署。版本和表名检查无法覆盖列、索引或数据差异。
首次升级会创建默认部门，重复运行保留部门名称、启停状态和成员归属。新增迁移见[迁移指南](../../migrate/README.md)。

### 旧迁移链切换

旧链中的版本号无法直接由新链解析。仅对需要保留的旧库执行以下一次性切换。先在备份恢复出的副本上演练，再在停写的原库上重复核对和切换。

1. 用保留旧链的代码查看 `alembic current`。已登记旧版本的库用旧代码升级至 `0079_capabilities`，核实历史数据回填已完成。已有业务表却未登记版本时先核对建库来源，确认是否由旧 Worker 按完整模型建表。缺失的历史升级要用相应旧版本处理。
2. 新建独立的空对照库，用新代码指向该库执行 `uv run --no-sync alembic upgrade 0001_initial`。在同一 PostgreSQL 主版本下，分别导出对照库和待切换库的业务结构。示例使用默认的 `public` schema。以下变量使用 libpq 连接串，不带 SQLAlchemy 驱动名。

   ```bash
   pg_dump --schema=public --schema-only --no-owner --no-privileges --exclude-table=alembic_version "$REFERENCE_DSN" > baseline.sql
   pg_dump --schema=public --schema-only --no-owner --no-privileges --exclude-table=alembic_version "$EXISTING_DSN" > existing.sql
   diff -u baseline.sql existing.sql
   ```

3. 核对业务表的列、类型、默认值、序列、约束、外键及索引条件。单独识别转储工具生成的随机标记和 LangGraph 自管表。检查默认部门、成员权限、会话与执行记录等数据。发现未解释的差异就停止切换，在副本上修复并复核。
4. **仅当结构和数据都已核对，且备份可恢复时**，用新代码将 `DATABASE_URL` 指回待切换库。下列第一条命令替换 Alembic 版本记录，既不建表也不回填数据。固定登记到基线，之后再执行后续增量迁移。

   ```bash
   uv run --no-sync alembic stamp --purge 0001_initial
   uv run --no-sync alembic upgrade head
   uv run --no-sync alembic current --check-heads
   uv run --no-sync alembic check
   ```

5. 复核数据和版本后，按[已切换的数据库](#空库和已切换的数据库)执行部署初始化并恢复服务。初始基线拒绝删除业务表。跨基线回退使用配套的旧代码、备份和原加密配置，保留故障现场供排查。

## 本地基础设施和服务

本机使用官方 one-click/systemd Cube 节点时，安装、模板和验证步骤见[本机 Cube 部署](../../docker/cube/HOST-DEPLOYMENT.md)。该模式下 API、Worker 和沙箱服务从源码启动，只用下面的 Compose 命令启动业务依赖，不启动根 Compose 中的 Cube 服务。

在 WSL 中进行源码开发时，先启动依赖服务，并按[数据库迁移](#数据库迁移)选择对应流程。空库和已切换的库可直接执行以下命令。

```bash
docker compose up -d --wait postgres redis rustfs milvus neo4j
uv run --no-sync python -m backend.bootstrap.app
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

生产环境使用 `docker-compose.prod.yml` 覆盖配置。先从 `.env.template` 准备未提交的 `.env.prod`，填写生产凭据，至少设置 `POSTGRES_PASSWORD`、`MINIO_ACCESS_KEY`、`MINIO_SECRET_KEY` 以及应用所需的 `JWT_SECRET`、`MODEL_CREDENTIAL_KEY`。运行沙箱服务时还需配置 `SANDBOX_SERVICE_SECRET`，并准备 Cube 节点或使用 [Docker 执行后端](#docker-执行后端)。数据库密码会写入连接 URL，请使用 URL 安全字符。先按[数据库迁移](#数据库迁移)核对旧库。对空库或已切换的库执行以下命令。

```bash
prod=(docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml)
"${prod[@]}" up -d --build
"${prod[@]}" logs app-init
```

此覆盖文件让 `app-init`、API 和 Worker 读取 `.env.prod`，沙箱服务只接收 Compose 显式传入的变量。仅将 API 的 `5050` 端口绑定到本机，Cube 控制/调试端口保留 loopback 绑定，计算节点使用 host network，其余基础设施端口关闭。同一主机上的开发和生产配置使用相同容器名与数据目录，因此应选择其中一套运行。

## 后端定向验证

```bash
uv run --no-sync python -m compileall -q backend
git diff --check
```

除非已经安装并实际运行对应测试，否则不要报告验证结果。如果 `uv run` 因本地缓存权限受阻，请使用仓库虚拟环境，例如 `.venv/bin/python -m compileall -q <paths>`。

使用 Compose Worker 时，修改后端源码后必须重建镜像，因为 Worker 镜像没有绑定挂载当前工作区。

## 后端测试分层

先运行 `uv sync --locked`。单元和离线测试可保留开发用的 `.env`。pytest 在收集前按测试组筛选配置，关闭应用和依赖库自动加载 `.env` 的行为，并为每次运行分配临时工作目录。启动 PostgreSQL、Redis 或本机 API 的服务与系统测试仍要求无 `.env` 的独立检出目录。自动启动服务需要 Linux、Docker Compose 和 OpenSSL。

本地配置可选。首次使用时，将[测试模板](../../test/.env.test.example)复制为 `test/.env.test`，仅填写专用测试值。Git 忽略本地文件。普通测试和自动服务无需填写账号或连接地址。

```bash
cp -n test/.env.test.example test/.env.test
bash .github/workflows/scripts/test_backend.sh unit
```

- [测试入口](../../test/support/suite_environment.py)优先使用进程中已设置的值（包括空字符串），其次读取本组允许的 `test/.env.test` 变量，其余使用测试默认值。文件按字面值解析，不展开变量或执行命令。不要从开发配置复制密钥。
- `test_isolated.sh` 始终使用当次分配的服务连接。`test_backend.sh` 可从测试文件读取自备实例的 `SANDBOX_TEST_POSTGRES_URL` 和 `SANDBOX_TEST_REDIS_URL`。直接使用 pytest 时，单独选中服务目录或 API 用例才会从文件读取这些连接。
- 仅显式选择对应测试组或文件时，pytest 才会收到供应商、测试账号或视觉 MCP 的配置。普通测试不会因文件中填了密钥而自动调用真实模型。

| 分类 | 验证范围 | 命令 |
| --- | --- | --- |
| [单元测试](../../test/unit/) | 验证单个模块的业务规则、输入校验和协议转换 | `bash .github/workflows/scripts/test_backend.sh unit` |
| [集成测试](../../test/integration/) | 组件协作、SQLite 事务、工作区文件和[真实服务](../../test/integration/services/)。完整运行需要下文的测试环境 | `bash .github/workflows/scripts/test_isolated.sh integration` |
| [服务端 E2E](../../test/e2e/api/) | 启动 API、独立测试库和真实 Worker，验证 SSE、审批、排队、协作、撤权和 MCP 故障隔离 | `bash .github/workflows/scripts/test_isolated.sh e2e-api` |
| [知识库存储](../../test/e2e/api/test_knowledge.py) | 使用临时 Milvus、Neo4j、RustFS 运行存储集成，并用独立任务进程和临时 RustFS 核对解析、检索、引用与删除 | `bash .github/workflows/scripts/test_isolated.sh storage` |
| [浏览器](../../frontend/browser/) | Chromium 操作真实页面，分别使用受控响应和临时 API | 见下方浏览器命令 |
| [并发采样](../../test/e2e/api/performance.py) | 不同数量的 Worker 和并发账号分别执行固定回放 | `bash .github/workflows/scripts/test_isolated.sh performance` |
| [独立供应商探针](../../test/e2e/api/provider.py) | 临时 API、独立普通用户和真实 Worker 核对流式文本、执行结果及历史 | `bash .github/workflows/scripts/test_isolated.sh provider` |
| [模型 E2E](../../test/e2e/test_leader_agent_stream.py) | 在已部署的测试环境验证多轮对话、真实搜索、跨会话协作和工具审批 | `bash .github/workflows/scripts/test_backend.sh e2e` |

按业务模块查找已有用例，优先扩充已有场景。跨模块行为通过真实的 HTTP 路由、SQLite、临时工作区或执行图验证，核心用户流程放在 E2E。单独验证 Docker、PostgreSQL 或 Redis 组件协作的用例放到 `test/integration/services/`。[共用代码](../../test/support/)存放测试夹具和辅助客户端。

[自动入口](../../.github/workflows/scripts/test_isolated.sh)为每次运行创建一个[临时 Compose 项目](../../test/support/compose.test.yml)。PostgreSQL 和 Redis 只绑定回环地址的随机端口。每次新建数据库密码，使用内存文件系统，脚本退出时回收自己的容器、卷和网络。可用 `bash .github/workflows/scripts/test_isolated.sh services` 单独运行服务组。完整集成和服务组需要 LibreOffice Writer 以及 `python:3.13-slim` 镜像。

[API 夹具](../../test/e2e/api/conftest.py)按服务栈创建随机数据库、队列、存储桶、密钥和工作区。管理员和普通用户通过 HTTP 注册。用例可在同一栈中复用账号和数据库。测试结束时回收临时库和队列。浏览器测试只接收临时 API 地址。`npm run test:browser` 单独检查浏览器测试的类型，测试构建忽略开发代理和业务环境文件。Docker 构建时通过 [.dockerignore](../../.dockerignore) 排除测试目录、本地环境文件和报告。

CI 或自备服务可使用[后端测试脚本](../../.github/workflows/scripts/test_backend.sh)。服务组和系统组需显式设置 `SANDBOX_TEST_POSTGRES_URL`（专用实例，账号有建库权限）和 `SANDBOX_TEST_REDIS_URL`（可丢弃的独立 Redis 库）。该入口保留自备实例。请使用测试专用资源。

`e2e-api` 使用本机模型回放，检查成功、失败、取消和恢复后的 SSE、会话历史及持久状态。存储脚本需要 Docker Compose，按运行创建项目并通过回环随机端口连接。存储组默认排除需要另行配置本地模型的测试。使用自备的专用存储时可直接运行 `bash .github/workflows/scripts/test_backend.sh storage`，同时按[存储用例](../../test/integration/services/test_knowledge_storage.py)配置端点、凭据和可选模型。

浏览器在临时构建完成后通过回环地址的 4183 端口访问应用。受控场景覆盖上传、停止、刷新、流式重连、拒绝审批、引用跳转和协作会话切换。联跑场景在临时 API 注册、登录并验证会话改名后刷新仍能回读。

```bash
(
  cd frontend
  npm ci
  npx playwright install --with-deps --only-shell chromium
  npm run test:browser
)
bash .github/workflows/scripts/test_isolated.sh browser
```

并发组默认用 1、2 个 Worker 分别服务 1、3 个用户，每用户运行 2 轮。可用 `PERF_WORKERS`、`PERF_USERS` 和 `PERF_ROUNDS` 指定逗号分隔的取值，每批最多 500 次请求。结果写入 `${TEST_REPORT_DIR:-.pytest_cache}/performance.json`，记录排队、首个文本分片和完成耗时的 p50/p95，以及错误率和吞吐。请求错误会使该组失败。请在相同资源条件下比较结果。

独立供应商探针只在显式运行时使用 OpenAI 兼容端点。配置专用的 `TEST_PROVIDER_BASE_URL`、`TEST_PROVIDER_MODEL` 和 `TEST_PROVIDER_API_KEY`，也可在 GitHub 的 `provider-test` 环境设置前两项变量及最后一项 Secret，再手动触发[独立探针](../../.github/workflows/provider-probe.yml)。探针只提交一轮用户输入。真实供应商会产生用量，失败时 Worker 可能重试。常规 CI 使用本机回放。外部视觉 MCP 只在显式选择 `test/integration/extension/test_vision_mcp.py` 时接收 `VISION_TEST_URLS` 和 `VISION_TEST_IMAGE`。

`e2e` 需要已部署的 API、Worker、支持工具调用的模型、网络搜索和协作工具。使用独立测试账号，设置 `AGENT_STACK_SMOKE_TOKEN` 和 `AGENT_STACK_SMOKE_MODEL_SPEC`（格式为 `provider_id:model_id`）。通过测试脚本运行时还需显式提供 `AGENT_STACK_SMOKE_BASE_URL` 指向测试部署。测试会保留会话并产生真实模型用量。审批用例会请求创建随机命名的工作区文件，拒绝执行后检查文件仍不存在。必需配置缺失或选中用例跳过时，服务和 E2E 检查失败。

如需验证 Langfuse 上报，在 `test/.env.test` 或进程环境中一起设置 `TEST_LANGFUSE_BASE_URL`、`TEST_LANGFUSE_PUBLIC_KEY` 和 `TEST_LANGFUSE_SECRET_KEY`。使用支持 [Observations API v2](https://langfuse.com/docs/api-and-data-platform/features/public-api) 的测试项目。地址使用 HTTPS，本机回环地址也可使用 HTTP。

- `e2e-api` 的回放 Worker 会向该项目上报模型输入和工具数据，环境为 `test`。
- `e2e` 只回查该项目。已部署的 Worker 需要自行启用追踪并指向同一项目。即使测试端没有配置回查，已部署的 Worker 仍按自身配置决定是否上报。

两组的审批恢复用例在轮次完成后[回查追踪](../../test/support/langfuse.py)，分别核对对话与恢复的 Run ID、会话归属和已结束的父子观察。`e2e-api` 还核对执行中被取消的 Run。回查只重试查询，不重发模型请求。三项留空时，原有业务断言照常运行。配置不全、查询失败或重试后仍缺少记录都会使检查失败。

用 [Agent 执行评测](vision-mcp.md#agent-执行评测)核对 RGB 题单、追踪工具调用并重跑失败用例。需要连续处理遥感时间序列时，单独运行 [Earth-Bench 长程 E2E](vision-mcp.md#长程-e2e)。该场景会上传影像，并在同一会话累计多轮模型用量。

## CI 等价检查

[CI 工作流](../../.github/workflows/ci.yml) 在所有 Pull Request、向 `main` 推送、手动触发和每周一北京时间 04:17 运行。各组并行执行后，由 `CI required` 汇总结果。

| 任务 | 验证范围 |
| --- | --- |
| Backend Quality | 锁文件、Python 编译、Ruff、补丁空白检查。格式检查覆盖 Sandbox 和 Workspace，类型检查还覆盖 Worker 租约。 |
| Backend Tests | 运行单元测试、本地 ONNX OCR 和本地集成测试，统计离线行覆盖率。检查全部 E2E 能否被 pytest 收集。模型 E2E 需在测试环境单独运行。 |
| Sandbox Integration | 使用 Docker、PostgreSQL、Redis 和 ARQ 验证迁移、派发、取消、容器复用、终态通知与崩溃巡检。使用 LibreOffice Writer 验证 DOCX 预览。选中的测试只要有一项跳过，检查就会失败。 |
| Frontend | ESLint、规则测试、Vitest、TypeScript 和 Vite 构建。 |
| System | 分别运行服务端 E2E、知识库存储、浏览器和并发采样。每个任务独享 PostgreSQL 与 Redis。 |
| CI required | 所有上游任务都成功才通过。 |

CI 保留后端、Vitest、Chromium 测试报告 7 天。本地设置 `TEST_REPORT_DIR` 可收集后端 JUnit、最慢的 15 项和显式排除的路径。报告省略用例的标准输出、方括号内的参数值和异常堆栈。参见[系统测试的隔离与结果判定](decisions/implemented/2026-12-30-isolated-system-tests.md)。

自备专用 Milvus、Neo4j 和 RustFS 后，使用 `test_backend.sh` 运行 `integration` 或 `services` 时设置 `RUN_KNOWLEDGE_STORAGE_TEST=1` 可同时运行真实存储测试。

在仓库根目录安装锁定的依赖并运行离线测试。

```bash
uv sync --locked
RUN_KNOWLEDGE_OCR_TEST=1 bash .github/workflows/scripts/test_backend.sh offline
```

[后端测试脚本](../../.github/workflows/scripts/test_backend.sh) 在离线阶段运行知识库用例，服务集成阶段使用 PostgreSQL 验证领取、发布和清理。真实模型冒烟测试需要单独提供测试账号和模型配置。

在隔离的测试环境完成数据库升级，启动同一版本的 API 和 Agent Worker，接入相同的 PostgreSQL 和 Redis。在服务端启用支持工具调用的聊天模型。以下[协作冒烟测试](../../test/e2e/test_leader_agent_stream.py)会创建会话、保留消息，并产生真实模型用量。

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
