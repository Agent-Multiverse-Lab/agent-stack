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
- 仅 `execute` 向独立 ARQ 队列提交命令。Worker 在当前工具调用中限时等待回执。沙箱服务负责 Cube VM 的获取、复用、释放和空闲暂停。
- Worker 与沙箱服务使用共享密钥加密并认证命令和回执。队列参数只包含命令编号。沙箱服务先用 `GETEX` 读取请求，在获取 VM 前后检查 Run、用户、会话与 Worker 租约。命令启动前用 `GETDEL` 原子领取并核对原始密文。
- 命令失败或回执丢失时返回工具错误。队列不自动重试命令，避免重复写文件。PostgreSQL 继续负责 Run 状态，Redis 只保存短期请求和结果。

## 替代方案

在 Worker 进程内按需创建 VM 也能消除文件预览的冷启动，但每个 Worker 都要配置 Cube 凭据并管理 VM。
独立 HTTP 服务可以直接返回结果，但需要增加服务发现和请求并发控制。独立 ARQ 队列可以沿用现有 Redis 部署，并单独配置并发数。

## 后果

- API、Worker 与 Cube 节点必须看到同一份工作目录。现有用户文件无需迁移。停止沙箱服务后仍可管理文件，命令不会回退到宿主机执行。
- 当前按单个沙箱服务进程部署。进程内按用户串行执行命令，同一用户的多个会话仍会看到彼此的文件修改。
- 准备期间调用方可以删除待执行请求，删除先于 `GETDEL` 生效时，命令不会启动。若撤销未送达 Redis 或命令已经领取，命令仍可能运行到完成或超时。

## 验证

- `test/test_sandbox_workspace_service.py` 和 `test/test_composite_backend.py` 覆盖文件操作、路径边界与主子 Agent 路由。
- `test/test_sandbox_service.py` 覆盖命令领取、租约失效、执行回执与失败处理。
- `test/test_sandbox_deployment.py` 检查进程依赖和配置隔离。端到端验证步骤见[开发指南](../../development.md#sandbox-service)。
