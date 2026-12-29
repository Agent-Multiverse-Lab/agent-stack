# Turn 统一管理执行段与结果

状态：implemented\
类型：architecture\
Owner：Agent 服务、Run 仓储与 Worker

## 问题

运行中的对话可能在模型首次返回之前收到转向。将让位标为完成，会使结果读取端找不到回答。另一个风险是先保存回答再由 Worker 单独完成 Run。两次提交之间失联会留下可见的回答与失败的 Run。

## 决策

派发、人工恢复、取消、检查点结算和消息持久化的职责划分见[轮次与输入回执](2026-12-22-turn-resources.md)。Worker 负责执行租约、发事件、唤醒和补投。

每个会话至多有一个开放 Turn。创建执行段时同步记录 `current_run_id`。委派查询使用结果指针或当前指针，创建时间只用于迁移旧数据。

| 事件 | Run | Turn |
| --- | --- | --- |
| 正常回答 | 绑定本段的 AI 消息，进入 `completed` | 记录 `result_run_id` 并关闭 |
| 安全点让位 | 旧段 `yielded`，消费优先输入并创建后继 | 保持开放，切换当前段，保留子任务 |
| 提问 | 当前段 `interrupted` | 记录等待点，合法回答只生成一个后继 |
| 等待子任务 | 当前段 `interrupted` 并释放租约 | 保存协作等待条件，满足后在同轮创建恢复 Run |
| 失败或取消 | 终止目标执行，其他会话继续工作 | 清除等待点，关闭本轮 |

正常对话和恢复共用一次业务结算。会话、Run 和 execution 加锁后检查租约，校验当前 Turn 及待转向请求。业务输出、Run 终态、Turn 指针和转向后继一起提交。提交失败时一起回滚。图自身的 checkpoint 存储与外部队列分别管理。错误或取消时保存的部分消息不能完成轮次。

Worker 根据提交回执发布事件。转向投递暂时失败时保留原后继，由 pending 巡检补投。普通输入仍遵循[请求队列策略](2026-11-29-request-dispatch-lifecycle.md)。事件过期后按消息 ID 用持久正文替换增量，避免重复追加。

## 替代方案

- 继续把转向视为独立任务会失去同一轮的结果归属，还需单独解释无输出的成功状态。
- 原地重新领取 Run 能沿用旧版唤醒协议，但会混合多次恢复的审计记录。现在仅对升级前的挂起记录保留这一兼容路径。
- 把每种转换分别放进独立 Service 会把同一事务的锁顺序和提交点分散在多个入口。

## 后果

部署前应用 [0046 迁移](../../../../migrate/versions/0046_turn_lifecycle.py)，协调切换 Worker、API 和前端。旧 Worker 不识别 `yielded`。旧版已完成但没有匹配回答的记录保留空结果指针。旧人工等待点只校验 Run 归属，新等待点还会核对图提供的中断 ID。

取消时有待清理资源或等待点的轮次保持 `cancel_requested`，确认清理后才关闭数据库等待点。整树停止与继续见[协作会话的访问、通信与停止](2026-12-23-session-cooperation.md)。输入等待支持截止时间，见[协作会话与检查点恢复](2026-12-22-cooperation-sessions.md)。图检查点与沙箱收尾见[取消和资源清理](2026-12-24-run-recovery.md#取消和资源清理)。

## 验证

- [轮次事务测试](../../../../test/integration/agent/test_turn_service.py) 覆盖首轮转向、后继失败回滚、无效输出、恢复重放与取消竞争。
- [迁移测试](../../../../test/integration/services/test_agent_run_execution_schema.py) 覆盖恢复链和历史输出归属，[租约测试](../../../../test/integration/agent/test_agent_run_lease.py) 覆盖锁等待跨过有效期。
- [Worker 事件测试](../../../../test/integration/services/test_worker_recovery.py) 与[前端事件测试](../../../../frontend/src/pages/chat/hooks/useThread.test.tsx) 覆盖已提交回执和正文重放。
