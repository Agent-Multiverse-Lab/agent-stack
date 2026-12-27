# Session 分支与 Turn 的生命周期

| 状态 | 类型 | 涉及模块 |
| --- | --- | --- |
| proposed | architecture | 会话、请求派发、Run、Worker |

当前实现及 0043 之后的会话关系表见 [Agent 扩展与跨会话协作](../implemented/2026-12-15-agent-extensions.md)。

## 问题与目标

用户让 A 写报告，A 请 B 查资料。B 使用单独的子会话和检查点。A 与 B 各自拥有一轮任务。用户停止 A 的这一轮时，需要找到它委派的 B，同时保留后续排队的输入和其他独立任务。

**Session 维护分支，Turn 记录本会话的一轮任务，Run 记录这次执行及调用来源。** 同一个 Session 保留多个历史 Turn 和多条排队输入，同时最多有一个未结束的 Turn。一个 Turn 可以关联本会话的多个 Run。

## 方案与取舍

### 建表范围

首阶段只落实 [AgentTurn 和 AgentRun 的关联](../../../../backend/infrastructure/database/models.py)、索引与约束。旧 Run 保留原有数据。派发路径仍可写入没有轮次的 Run，等待、恢复和整轮停止留待后续接入。

| agent_turn 列 | 含义 |
| --- | --- |
| `id` | 独立的轮次标识，ORM 默认生成 UUID |
| `agent_session_id` | 本轮所属会话，关联 `agent_session.id` |
| `status` | 默认 `running`，与各个 Run 的状态分开记录 |
| `created_at` | 本轮建立时间 |
| `finished_at` | 仅终态有值，不早于创建时间 |

- 未结束状态包括 `running`、`waiting` 和 `cancel_requested`。部分唯一索引 `UNIQUE (agent_session_id) WHERE finished_at IS NULL` 保证等待和取消期间仍占用当前轮的位置。
- 终态包括 `completed`、`failed` 和 `cancelled`。状态和结束时间同时写入。查询同一会话的历史时，按创建时间和 ID 倒序分页。
- `agent_run` 的复合外键 `(turn_id, agent_session_id)` 引用 `agent_turn` 的 `(id, agent_session_id)`。Run 绑定 Turn 时数据库拒绝跨会话绑定。按 `(turn_id, agent_status)` 查询本轮的 Run。

### A 委派 B 的记录示例

| 动作 | Session | Turn | Run | 来源 Run |
| --- | --- | --- | --- | --- |
| 用户输入派发给 A | S1 | T1 | R1 | 空 |
| A 委派 B | S2 | T2 | R2 | R1 |
| B 收到人工回答 | S2 | T2 | R3，类型为 `resume` | R2 |
| B 交付，A 从工具等待中恢复 | S1 | T1 | R1 新增一次 Execution | 空 |
| A 显式发起独立任务 | S3 | T3 | R4 | R1 |
| T1 结束后派发下一个输入 | S1 | T4 | R5 | 空 |

[会话关系](../../../../backend/infrastructure/database/models.py)在 `subagent_session_relation` 中记录 S1 与 S2，以及创建 S2 的 R1。`agent_run.created_by_run_id` 记录每次调用的直接来源。R2 与 R4 都来自 R1，只有 R2 属于 S1 发起的内部委派。R3 继续处理 T2，保留原来的会话关系。

### 后续接入方案

1. [用户请求](../../../../backend/services/agent_service/execution/requests.py)沿用 `agent_run_request` 和输入消息。排队、被拒绝或派发前撤回的输入没有 Turn。[派发](../../../../backend/services/agent_service/repositories/agent_run_request_queue_repository.py)在会话锁下把 Turn、首个 Run、输入绑定与请求更新放入同一保存点，冲突时一起回滚。重试同一请求返回已有记录。
2. [内部委派](../../../../backend/services/agent_service/collaboration/dispatch.py)在同一事务内创建子会话、会话关系、该会话的首个 Turn 和 Run。A 可以并行委派多个任务，由等待条件决定何时挂起。
3. B 仍在执行时，A 的 Run 可以挂起，T1 保持 `running`。若 T2 需要审批且 T1 没有其他可继续推进的分支，两轮都可以处于 `waiting`。人工回答在 T2 下新建 [resume Run](../../../../backend/services/agent_service/execution/runs.py)。A 等待 T2 的最终结果，R2 的 `interrupted` 仅结束这次 Run。
4. 停止 T1 时，校验权限并锁定 T1。以本轮的 Run 为起点，结合有效的子会话关系和内部委派 Run 的调用来源，找到 R2 所属的 T2。处理 T2 时覆盖本轮全部 Run，包括 R3，递归查找它们发起的委派。保留独立的 T3、S2 的其他轮次和排队输入。
5. 派发、恢复和取消按调用顺序锁定相关轮次，再锁 Run 并复核状态。取消先提交时拒绝迟到的委派与人工回答，已结束的轮次保留原结果。停止后按[队列规则](../../../../backend/services/agent_service/execution/request_queue.py)暂停，用户选择继续时才派发下一条输入。

## 替代方案

给 Turn 再加一层父子关联会重复记录委派关系。只按 Session 遍历又无法区分同一会话前后的任务。使用会话关系确定分支，结合 Run 的调用来源确定本轮实际委派的任务。

## 核心验收场景

- [表结构与迁移测试](../../../../test/integration/services/test_agent_run_execution_schema.py)覆盖单会话并发限制、跨会话误绑、人工恢复，以及升级后保留轮次、会话关系和 Run 调用来源。
- 后续接入时验证同一输入重复提交只创建一轮，B 经人工回答恢复后仍然只向 A 交付一次结果。
- 停止 T1 时，T2 随之停止，T3 继续运行。即使请求在 T4 启动后重复到达，也不会取消 T4。
