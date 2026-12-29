# 工作区与命令执行分离

状态：implemented

类型：architecture

Owner：Workspace、Agent Worker、Sandbox Service

## 问题

文件面板和 Agent 文件工具过去都要先获取 Cube VM。即使只预览一个文件，也会受 VM 启动时间和节点可用性影响。API 和 Worker 还要分别管理执行资源。

## 决策

- Workspace 沿用 `SAVE_DIR/workspaces/{uid}`，同一用户的会话共用文件。API 先检查会话归属，再访问用户目录。主、子 Agent 共用工作区和只读技能目录。
- Agent 和 API 共用工作区文件操作。逐层打开目录并使用目录描述符访问普通文件，禁止跟随符号链接。若 `outputs` 已被同名文件占用，保留其内容，其他文件仍可访问。
- 保留现有文件接口和虚拟路径。文件面板的 `sandbox_id` 表示逻辑工作区，返回的状态不反映 VM 是否运行。
- `execute` 向独立 ARQ 队列提交命令，Worker 限时等待回执。沙箱服务在启动时按部署配置选择后端。Cube 按用户和[Agent 技能视图](2026-12-14-agent-skills.md)发现和复用 VM。Docker 在 Run 的首次命令到来时准备容器，每条通过启动检查的命令在该容器内启动单独的进程。两者都将用户目录挂载到 `/workspace`，将选定的技能目录只读挂载到 `/skill`。
- 对于单机 Docker，使用全局唯一的 Run ID 生成容器名 `agent-stack-run-<run_id>`。Docker 分配物理容器 ID，并保存 Run 标签。并发创建遇到同名冲突时，先核对现有容器的标签和挂载，再使用其物理 ID 执行命令。避免在 Docker 和 Redis 之间双写一份映射。
- Agent Worker 提交终态后向沙箱队列投递回收通知。沙箱服务查询 PostgreSQL 核实终态，按物理 ID 删除容器。它也在启动时和运行期间巡检带 Run 标签的容器。Worker 在提交后退出、队列丢失通知或删除暂时失败时，巡检会再次核对。终态包括 `completed`、`failed`、`cancelled`、`interrupted`。
- Worker 与沙箱服务使用共享密钥加密并认证命令和回执。队列参数只包含命令编号。沙箱服务先用 `GETEX` 读取请求，在准备执行环境前后检查 Run、用户、会话与 Worker 租约。命令启动前用 `GETDEL` 原子领取并核对原始密文。
- Docker 领取请求后还需要启动空闲容器、登记 exec。沙箱服务在发送 `exec/start` 前锁定同一条 Run，重新检查运行状态、身份、执行归属和租约。取消或终态先提交时拒绝启动。启动先取得锁时，等 Docker 返回响应头后释放锁，再读取输出。等待锁和启动握手合计限时 5 秒。
- 命令失败或回执丢失时返回工具错误。队列不自动重试命令，避免重复写文件。PostgreSQL 继续负责 Run 状态，Redis 只保存短期请求和结果。

### Docker 命令与回收

Docker 模式下 API、Agent Worker 和沙箱服务都使用相同的后端标识。只有沙箱服务可以操作 Docker。容器按 Run 和本次执行归属复用。重试沿用 Run ID，但必须先确认上一执行的容器已删除。用户工作区按原有挂载保留，重建会丢弃该容器的临时文件和后台进程。

[容器和命令登记](../../../../backend/services/agent_service/models/docker_sandbox.py)分开保存。每个容器关联一组活动命令，只存编号、期限和取消标记。Run、实例、命令依次加锁，锁内检查用户、租约、代次和剩余名额。独立命令并行运行，锁只覆盖准备、登记和启动握手。服务不把命令文本、输出或凭据写入登记表。正常退出只删除本条命令记录。

单条命令取消使用 `POST /api/sandbox/runtime/{generation}/commands/{command_id}/cancel`。用户只能操作当前有权访问的会话，代次或命令失效时返回 404。202 表示已登记取消。命令的进程组确认退出后才释放名额。输出断开和执行期限到达也走单命令回收，失败保留记录并重试。单条命令的取消不能删除同一容器中的其他工作。

单轮取消、整树停止、租约失效和重试仍按 Run 回收整个容器。回收过程重新取得 Run 锁并核对物理 ID，确认容器消失后才能清除实例和全部命令。人工重建须指定当前实例代次，所有命令（包括正在取消的命令）结束后才可重建。

### Docker 并发与容量

首次创建容器使用 PostgreSQL 事务级咨询锁，统计同一执行节点受管容器，包含尚未启动或已停止但尚未回收的实例。复用现有容器无需申请创建名额。每个容器的并发限制由 Run 行锁保护。超过限制时明确拒绝请求，避免占用队列等待或重放命令。ARQ 作业数仍限制整个沙箱服务的吞吐。

## 替代方案

只依赖 Docker 标签可以找到容器，但无法区分正在运行的命令、已归还的命令和断开连接的命令。引入命令登记需要额外的事务，换来独立于 ARQ 通知的恢复和按用户授权的状态查询。


在 Worker 进程内按需创建 VM 也能消除文件预览的冷启动，但每个 Worker 都要配置 Cube 凭据并管理 VM。
让每个请求自行选择后端会把节点权限和部署策略带入 Agent 请求。服务进程固定使用一个后端，准备或执行失败时直接返回错误，避免跨后端重放。
只做最后一次无锁查询仍允许取消在查询和启动之间提交。持锁等到命令结束会阻塞取消和续租。短事务只覆盖 Docker 启动请求，代价是每次启动多一次数据库校验，取消可能短暂等待握手。
独立 HTTP 服务可以直接返回结果，但需要增加服务发现和请求并发控制。独立 ARQ 队列可以沿用现有 Redis 部署，并单独配置并发数。

## 后果

- API、Worker、沙箱服务与执行节点必须看到同一份工作目录。现有用户文件无需迁移。停止沙箱服务后仍可管理文件，命令不会回退到宿主机执行。
- Docker 模式仅为沙箱服务挂载本机 Docker 套接字。同一 Run 的后续命令可读取之前写入 `/tmp` 的文件。[命令监督器](../../../../backend/sandbox/providers/docker/commands.py)通过容器内的 Python 3 为每条命令启动独立的 Bash 进程组。命令退出后清理组内后台进程，主动通过 `setsid` 脱离进程组的进程仍须由容器回收。取消标记保留到容器回收，避免迟到的启动请求执行用户命令。容器回收时临时文件和进程一同清除，用户仍可通过文件面板访问 `/workspace/outputs` 的产物。已停止的容器会返回执行错误，避免静默丢失 Run 的临时状态。
- Docker 允许同一用户不同 Run、同一 Run 的多个命令并行。用户工作区仍然共享，工具调用方应为独立任务选择不同输出路径，对同一文件的写操作依次执行。Cube 沿用用户级串行。
- 准备期间调用方可以删除待执行请求，删除先于 `GETDEL` 生效时，命令不会启动。Docker 在领取前登记命令，领取后再次在锁内核对是否取消。调用方协程被取消或超时时尝试登记停止，进程崩溃时由期限和执行租约兜底。停止命令不回滚已写文件。

[迁移 0055](../../../../migrate/versions/0055_docker_sandbox.py) 创建实例登记表。[迁移 0056](../../../../migrate/versions/0056_docker_commands.py) 将活动命令拆到独立表。尚有旧命令的容器缺少进程组监督器，迁移时标记为整容器回收。升级前需排空旧任务，降级前必须完成回收。`GET /api/sandbox/runtime` 返回当前用户可访问的实例和按期限、编号排序的 `commands`。原有 `command_id`、`deadline` 对应首条命令，空闲时为 `null`。`POST /api/sandbox/runtime/{generation}/rebuild` 对空闲实例登记回收请求并返回 202。旧代次或无权访问时返回 404，命令执行期间返回 409。下一次执行命令时再创建环境。

## 验证

- `test/integration/sandbox/test_sandbox_workspace_service.py` 和 `test/integration/sandbox/test_composite_backend.py` 覆盖文件操作、路径边界与主子 Agent 路由。
- `test/integration/services/test_sandbox_service.py` 覆盖命令领取、租约失效、执行回执与失败处理。
- `test/integration/services/test_sandbox_docker.py` 覆盖领取后取消、启动与取消排序、并发创建、同一 Run 并行命令的独立取消、同一用户并行 Run 的工作区共享和重复回收。集成测试让 Worker 子进程在 PostgreSQL 提交终态后、投递回收任务前退出，验证巡检和持久产物。
- `test/integration/sandbox/test_sandbox_deployment.py` 检查进程依赖和配置隔离。端到端验证步骤见[开发指南](../../development.md#sandbox-service)。
