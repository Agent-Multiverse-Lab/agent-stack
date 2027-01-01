# Agent 取消、故障收尾与重启恢复

状态：implemented
类型：architecture
Owner：Agent 服务、Worker、沙箱服务与任务调度

## 问题

进程可能在数据库提交后、Redis 投递前退出，也可能在工具已经生效后失联。前一种情况需要补投，后一种情况无法从队列消息判断外部操作是否完成。取消等待还涉及独立的 LangGraph 检查点和 Docker 资源。

## 决策

会话消息、应用输入和定时计划触发的 Run 统一交给 ARQ Worker 执行。PostgreSQL 保存任务状态，Redis 通知可以重复或丢失。[Worker](../../../../backend/worker/lifespan.py) 在启动时和每轮巡检后间隔 30 秒执行恢复。各阶段独立报告失败，后续阶段继续运行。旧通知和并发巡检都必须重新检查记录当前的归属和状态。

| 持久状态 | 恢复动作 |
| --- | --- |
| Request 为 `queued`，尚无 Run | 按会话锁定队头，重新检查队列策略、整树停止状态和清理进度。普通输入在队列暂停时继续等待。 |
| Run 为 `pending`，尚未认领 | 保留原 Run ID 补投，跳过已有活动执行、过期轮次和未就绪的等待。由数据库认领决定谁执行。停机时长不触发失败。 |
| Run 为 `running` | 每 30 秒续期，租约有效期 120 秒。重启时保留有效租约。过期后复查并关闭执行与审计行，记录 `failed/LeaseExpired`。 |
| Run 为 `cancel_requested` | 停止续租。由持有者收尾，失联后按取消结算。没有持有者和有效租约的遗留取消也由巡检处理。 |
| Run 已完成、失败、取消或让位 | 保留原结论和已提交结果。关闭残留执行并处理待回收资源。转向后继沿用自己的 ID 补投。 |
| Turn 等待人工或协作 | 保留人工等待。子任务结束、协作事件到达或超过截止时间时，锁定当前等待点，在同一轮次只创建一个恢复段。 |

[执行任务](../../../../backend/worker/jobs/agent_run.py) 在进入 Agent 执行流前可因暂时性故障或 Worker 退出而释放租约。已认领的准备阶段含首次共最多尝试三次，数据库执行次数在 Redis 重投后仍有效。执行流开始后，退出记录 `WorkerShutdownError`，运行超时记录 `ExecutionTimeout`，普通异常保留错误类型。已提交终态优先。用户取消优先于并发失败。

### 取消和资源清理

- 先持久化取消，再尝试发送信号。未认领且没有待清理资源的任务可直接取消。需要清理时，Run 可先进入 `cancelled`，Turn 保持 `cancel_requested`，清理完成后才关闭轮次并通知等待方。
- [Run 表](../../../../backend/services/agent_service/models/runs.py)包含 `runtime_cleanup_pending`、`checkpoint_cleanup_pending` 和各自的部分索引。Docker 按 Run 隔离，执行结束或让出重试时在同一事务登记清理。沙箱服务锁定 Run 并确认容器已消失后清除标记。通知丢失时由巡检补发，沙箱也按标签发现升级前的遗留容器。Cube 共享环境沿用原生命周期。
- [取消等待](../../../../backend/services/agent_service/execution/cancellation_cleanup.py) 保留已完成工具的结果，清除挂起节点，只为尚无结果的工具调用补充取消消息。维护图禁止推理。已开始执行的轮次失败时也会登记检查点清理，未完成的工具标为结果未知，原失败原因保留。恢复段即使尚未认领，也可能已消费上一段的等待点，因此取消时同样登记清理。清理失败时保留标记，后续巡检继续重试。
- 清理期间阻止同会话后继执行。整树停止会复查仍在执行的成员，继续前必须完成停止和清理。单轮取消不撤销其他会话已接受的委派。

### 定时计划

[定时触发表](../../../../backend/infrastructure/database/models.py)记录 `agent_schedule_occurrence`。每个 Agent Worker 完成首次巡检后启动[调度器](../../../../backend/worker/scheduler.py)，空闲时每 5 秒检查到期计划。领取时按计划和原定时刻生成稳定 ID，在推进时钟的事务中写入 `dispatching`。第二个事务将 `submitted` 和普通输入一起提交。启动巡检和周期巡检都先补投停留至少 30 秒的未提交记录，再领取到期计划。

多个错过的周期合并触发一次，下次仍按原周期计算。上次派发、排队或轮次尚未完成时记录 `skipped`。业务错误记录 `failed`，停用计划把尚未派发的记录改为 `cancelled`。删除计划级联删除触发记录，已提交的输入保留。历史接口只向计划所有者返回记录，升级前的触发不补建历史。

## 替代方案

- 一律重放失联 Run 可能重复写文件或提交外部请求。一律失败则会丢弃已接收但还未开始的工作。以持久认领和执行阶段区分两类故障，执行中失联时由用户核对外部结果后决定是否重试。
- 仅在进程退出时执行清理无法覆盖强制终止。持久标记增加了读写和等待时间，但允许沙箱和 Worker 分别重启。
- 保留全局开关可以暂停所有计划，但 API 与 Worker 设置不一致时，用户可以创建计划，Worker 却跳过调度和补投。统一启用队列后，用户仍可单独停用计划。
- 在一次长事务中推进计划并调用请求服务会让锁持续到提交结束。单独记录触发意图后，派发可在重启后恢复，同时保留跳过和失败原因。

## 后果

API 和 Worker 必须连接同一 Redis 队列。[诊断接口](../../../../backend/api/router/dashboard/diagnostics.py)的运行设置不再包含队列启停字段。未设置 `REDIS_URL` 时，进程连接本机 Redis，避免把任务发送到预设的外部地址。

需要同时升级 API、Worker 和沙箱服务。旧库迁移和巡检健康检查见[开发指南](../../development.md#arq-worker)。持续清理失败会阻止相关会话继续运行。完整巡检成功后才刷新 90 秒的 Redis 健康标记。该标记反映巡检进度，具体任务结果仍查数据库。

## 验证

- [租约、重试与进程中止](../../../../test/integration/services/test_worker_recovery.py) 和 [ARQ 任务认领与重投](../../../../test/integration/services/test_arq_worker.py) 覆盖强制退出、取消竞争和副作用保护。
- [派发](../../../../test/integration/services/test_agent_run_request_dispatch.py)、[协作停止](../../../../test/integration/services/test_cooperation_runtime.py) 和[定时计划](../../../../test/integration/services/test_task_service.py)覆盖并发恢复、消息丢失和计划去重。
- [等待点](../../../../test/integration/agent/test_cancel_checkpoint.py) 和 [Docker 回收](../../../../test/integration/services/test_sandbox_docker.py) 覆盖并行工具结果、分步清理和重复通知。
