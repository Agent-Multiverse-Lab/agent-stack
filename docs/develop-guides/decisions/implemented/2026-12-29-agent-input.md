# 消费 AgentInput 时创建会话消息

状态：implemented
类型：architecture
Owner：Agent 服务、会话 API 与数据库迁移

## 问题

用户可以排队、撤回或转向。接收输入就创建消息会让未执行的请求占用历史顺序、参与活动统计，还要在取消和派发失败时同步两处状态。
调用方需要能通过输入标识找回原文和排队状态，Worker 则需要读取已绑定执行段的正式消息。

## 决策

[AgentInput](../../../../backend/services/agent_service/models/inputs.py) 独立保存一次提交的正文、图片、附件标识、元数据和运行配置。会话锁保护接收顺序和幂等检查。普通输入与对应的命令回执或定时触发记录一起提交。协作委派用稳定的输入标识去重。
[输入查询和队列](../../../../backend/services/agent_service/execution/request_queue.py)从输入记录读取正文。API 沿用原有输入标识、派发状态和事件。

[调度器](../../../../backend/services/agent_service/execution/scheduler.py)重新锁定会话和输入。普通派发先[创建 Turn 和 Run](../../../../backend/services/agent_service/execution/run_creation.py)，转向在原 Turn 创建后继 Run。
[消费输入](../../../../backend/services/agent_service/repositories/agent_input_repository.py)时，Run 处于 `pending`。调度器在同一事务内写入用户消息和有序附件引用，设置 Run 的输入消息标识，并将输入关联到消费它的 Run。提交后才投递 ARQ。
人工回答与协作唤醒沿用[原轮次](2026-12-22-turn-resources.md)，不会再次消费原输入。

`reject` 要求立即执行或拒绝。接收和裁决在同一个持锁事务中完成，避免其他消费者领取本应拒绝的请求。拒绝时附件保留在原位置。
排队取消、被拒绝或派发前校验失败只改变输入状态。附件归属在接收和消费时核验，排队期间失效的附件使对应输入失败。
[队列顺序、暂停和转向限制](2026-11-29-request-dispatch-lifecycle.md)继续生效。

## 替代方案

接收时预建消息并在查询时过滤，需要所有历史、搜索和统计入口识别输入状态。
等 Worker 取得执行租约再写消息，会让已派发的 Run 缺少输入指针，补投和认领还需要额外的去重逻辑。

## 后果

消费事务失败时，已接收的排队输入和回执仍可查询，原键重试或队列巡检可以继续派发。已消费输入保留原始内容，消息表单独保存执行历史，增加了已执行输入的存储量。
[增量迁移](../../../../migrate/versions/0002_agent_input.py)按用户和会话回填输入，移除已确认未消费的占位消息，保留执行历史及附件原件。消息的 `request_id` 长度上限从 64 调整到 128，与输入和 Run 一致。回退使用[升级前备份](../../development.md#数据库迁移)。

## 验证

- [队列事务](../../../../test/integration/agent/test_agent_run_request_queue.py)与[会话事件](../../../../test/integration/agent/test_request_dispatch_runtime.py)验证排队、撤回、拒绝、重放与回显。
- [派发集成](../../../../test/integration/services/test_agent_run_request_dispatch.py)验证并发领取、附件、消费回滚、重试及投递恢复。
- [转向结算](../../../../test/integration/agent/test_turn_service.py)与[协作委派](../../../../test/integration/agent/test_collaboration_model_binding.py)验证接续与委派消息归属。
- [迁移测试](../../../../test/integration/services/test_database_baseline.py)验证旧输入回填、消息保留及当前模型一致性。
