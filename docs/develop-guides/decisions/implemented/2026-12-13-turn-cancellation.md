# Turn 沙箱归属与并行取消

状态：implemented

类型：architecture

Owner：Agent Run、Agent Worker、Sandbox Service、Web 聊天页

## 问题

一次请求在等待用户回答后会启动新的 resume Run。按 Run 销毁环境会丢失临时文件，按用户共用 VM 又会在强制停止命令时影响其他任务。仅靠 Agent 提交终态后的回收通知，长时间阻塞的命令可能一直写入工作区。

## 决策

- 首个 chat Run 的 ID 同时是 `turn_id`。后续 resume 及子 Run 从同一用户的数据库父行继承归属。每个 Run 仍独立认领、续租和发布 SSE。
- 主任务按 Turn 持有一个执行环境。子 Run 使用各自的环境。Docker 用容器名、Run 和 Turn 标签定位，Cube 用用户、Turn 和环境所有者标签定位。物理 ID 由后端分配。
- 在准备执行环境前，服务锁定当前 Run 并在所有者行登记 `sandbox_backend`。命令开始前重新校验用户、会话、执行者、租约和状态。Docker 锁住启动握手，Cube 同步 SDK 在锁内提交线程池任务。等待命令输出期间释放行锁。
- Web 使用 `POST /api/agent/turns/{turn_id}/cancel`。通过会话锁与 resume 排序，同一事务设置当前主 Run 和活动子任务的取消状态。取消先提交时，迟到的正常完成不能覆盖取消。旧版 Run 取消入口继续可用。
- 提交后用 Redis 唤醒两个消费者。Agent Worker 每秒复核执行权，Sandbox Service 在命令队列之外每秒查找可回收资源。两者独立读取 PostgreSQL，均可在没有取消通知时推进。回收无需等待 Agent 的终态 SSE。
- 沙箱服务按身份删除实例，确认删除或不存在后清空登记。失败保留登记并重试。启动时和每 30 秒核对后端清单，补查迟到的实例。完整巡检与快速查库分开运行。
- `GET /api/agent/turns/{turn_id}` 汇总当前主 Run、活动子 Run 和待回收登记。主 Run 为 `cancelled` 但仍有活动子任务或登记时，Turn 继续返回 `cancel_requested`。Web 在 Run 结束后继续核对 Turn。
- 主 Run 中断后保留环境至空闲期限。超时回收后仍可恢复任务，临时目录重新创建。已完成、失败、取消的执行环境直接回收。工作区按用户持久保存，已落盘的写入不回滚。

此决定更新[工作区与命令执行分离](2026-12-08-sandbox-service-separation.md)中的执行环境归属和回收时机。

## 替代方案

- 串行等待 Agent 结束后再回收，省去独立查询，但长命令阻塞和 Agent 崩溃都会推迟停止。
- 单独向两个队列投递取消，延迟较低，消息丢失、队列满或消费者重启时缺少可核查的进度。
- 另建 Turn 状态表需要同步维护两份执行状态。当前采用主 Run 归属和资源登记派生状态。

## 后果

每个活跃 Run 增加周期查询。Cube 的隔离粒度变细，多个 Turn 和子任务会占用更多 VM。每条沙箱队列部署一个服务进程，创建与回收在该进程内互斥。数据库、节点或沙箱服务长时间不可用时，取消可能一直处于待确认状态。旧的用户级 VM 需单独处理。

## 验证

- [Turn 生命周期测试](../../../../test/test_turn_lifecycle.py)覆盖迁移、恢复、SQL 兜底、回收重试、子任务和持续写入。
- [Docker 测试](../../../../test/test_sandbox_docker.py)含真实 PostgreSQL 和 Docker 的条件用例。[Cube 测试](../../../../test/test_sandbox_provider_service.py)检查实例归属与删除范围。
- [聊天页测试](../../../../frontend/src/pages/chat/ChatPage.timer.test.tsx)覆盖恢复后停止及 Run 先结束的场景。见[开发指南](../../development.md#sandbox-service)。
