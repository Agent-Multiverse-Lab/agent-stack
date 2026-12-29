# 轮次与输入回执

状态：implemented
类型：architecture
Owner：Agent、会话 API、Worker 与聊天页

## 问题

分页历史里的最后一条消息可能来自较早的执行段。转向或回答问题以后，客户端若据此恢复订阅、取消运行或计算耗时，就可能操作错误的执行段。网络断开后重复提交还可能把两个不同的意图当成同一条输入。

## 决策

按职责拆分[会话、输入、轮次、执行与消息映射](../../../../backend/services/agent_service/models)。保留现有表名、Run 事件流与旧版客户端入口。[轮次结算规则](2026-12-21-turn-lifecycle.md)继续生效。

| 入口 | 职责 |
| --- | --- |
| [会话](../../../../backend/services/agent_service/sessions/management.py) | 管理对话和历史。列表批量获取每个会话的开放轮次或最近结束的轮次 |
| [输入](../../../../backend/services/agent_service/execution/requests.py)和[回执](../../../../backend/services/agent_service/repositories/input_receipt.py) | 在会话锁内冻结配置、接收输入、核对意图并记录回执 |
| [队列](../../../../backend/services/agent_service/execution/queue_control.py)和[调度](../../../../backend/services/agent_service/execution/scheduler.py) | 判定暂停与转向条件，按队头派发，提交后才投递，巡检补投 |
| [创建](../../../../backend/services/agent_service/execution/run_creation.py)和[结算](../../../../backend/services/agent_service/execution/run_lifecycle.py) | 绑定输入与执行段，校验租约，在同一事务内提交输出、终态与转向后继 |
| [执行](../../../../backend/services/agent_service/execution/runner.py)和[消息](../../../../backend/services/agent_service/execution/checkpoint_messages.py) | 运行聊天或恢复图，处理流事件、审计与检查点消息 |
| [轮次](../../../../backend/services/agent_service/execution/turns.py)和[对外表示](../../../../backend/services/agent_service/sessions/public_resources.py) | 校验会话归属，定位等待点、当前执行、结果与用量 |

[轮次路由](../../../../backend/api/router/public_v1/agents/turns.py)位于 `/api/v1/agents/sessions/{session_id}/turns`。列表使用 `after` 和 `order` 翻页。详情读取执行链与明确结果，`/{turn_id}/items` 仅返回该轮的历史。通过[会话事件](../../../../backend/api/router/public_v1/agents/events.py)恢复或取消时须指定 `turn_id` 和 `expected_run_id`。回答还需带上 `waitpoint_id` 和 `response.answers`。恢复沿用父段模型，重复回答不会重复投递。协作等待由 Worker 唤醒。用户从根会话回答子会话的人工提问时，还须在子会话的恢复事件中带上 `root_thread_id`，服务端会验证整条有效关系。前端根据 [current_turn](../../../../frontend/src/pages/chat/thread-turn.ts) 恢复整轮计时。

创建会话与提交事件都要求 `Idempotency-Key`。同一用户和会话内重试须复用原键。命令或输入内容不同返回 409。事件接收成功返回 202。通过 `GET /api/v1/agents/sessions/{session_id}/receipt?idempotency_key=…` 可找回接收时的标识。排队时尚未分配 Run，可按返回的输入标识查询后续派发。回执中不保存原始问题、回答与附件。

## 替代方案

按消息时间推断当前执行会受历史分页和让位影响。只依赖请求 ID 无法区分重试与改写。直接切换所有旧表和事件协议会使历史对话与已连接客户端失去恢复入口。

## 后果

部署前需执行 `alembic upgrade head`，新增[回执表](../../../../migrate/versions/0047_agent_input_receipt.py)。旧请求无需回填。回退该迁移会删除回执，已生成的输入和 Run 仍保留。当前系统沿用每次派发一个输入、每会话至多一条待转向输入的限制，暂停仍按队头和最近执行终态判定。

## 验证

- [轮次 HTTP 测试](../../../../test/integration/agent/test_turn_resources.py)覆盖隔离、分页、等待点、重放、结果归属和用量。
- [轮次事务测试](../../../../test/integration/agent/test_turn_service.py)覆盖让位、同轮恢复、取消竞争与失败回滚。
- [回执迁移](../../../../test/integration/agent/test_input_receipt_migration.py)、[请求服务](../../../../test/integration/agent/test_agent_run_request_service.py)和[队列操作](../../../../test/integration/agent/test_agent_run_request_queue.py)验证升级、回退与重复命令。
- [前端状态测试](../../../../frontend/src/pages/chat/hooks/useAgentRun.test.tsx)验证分页恢复、同轮计时和过期响应处理。
