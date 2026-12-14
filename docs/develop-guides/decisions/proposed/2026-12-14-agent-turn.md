# Agent Turn 的会话归属与委派关系

| 状态 | 类型 | 涉及模块 |
| --- | --- | --- |
| proposed | architecture | 会话、请求派发、Run、Worker |

## 问题与目标

用户让 A 写报告，A 请 B 查资料。B 使用独立的子会话和检查点。A 与 B 各自拥有一轮任务。用户停止 A 的这一轮时，需要找到它委派的 B，也要保留后续排队的输入和其他独立任务。

**同一个 Session 保留多轮历史和多条排队输入，同时最多有一个未结束的 Turn。一个 Turn 可以关联本会话内的多个 Run。**

## 方案与取舍

### 建表范围

首阶段只增加 [AgentTurn 和 AgentRun 的关联](../../../../backend/database/models.py)、索引与约束。已有记录保留原值，现有派发路径仍可写入没有轮次的 Run。派发、等待、恢复和整轮停止留待后续接入。

| agent_turn 列 | 含义 |
| --- | --- |
| `id` | 独立的轮次标识，ORM 默认生成 UUID |
| `agent_session_id` | 本轮所属会话，关联 `agent_session.id` |
| `parent_turn_id` | 直接委派本轮的 Turn，用户发起及显式独立任务留空 |
| `status` | 默认 `running`，与各个 Run 的状态分开记录 |
| `created_at` | 本轮建立时间 |
| `finished_at` | 仅终态有值，不早于创建时间 |

- 未结束的状态为 `running`、`waiting` 和 `cancel_requested`。部分唯一索引 `UNIQUE (agent_session_id) WHERE finished_at IS NULL` 保证等待和取消期间也只占一个位置。
- 终态为 `completed`、`failed` 和 `cancelled`。状态和结束时间同时写入。查询同一会话的历史时，按创建时间和 ID 倒序分页。
- `agent_run` 的复合外键 `(turn_id, agent_session_id)` 引用 `agent_turn` 的 `(id, agent_session_id)`。当 Run 绑定了 Turn，数据库会拒绝跨会话绑定。按 `(turn_id, agent_status)` 查询本轮的 Run。
- `parent_turn_id` 有单独索引，允许同一轮委派多个任务。自引用外键阻止引用不存在的轮次或删除仍被引用的父轮，检查约束阻止直接指向自己。后续创建服务负责核对用户、会话关系与祖先状态，只给新建的轮次指定父轮，避免形成环路。

### A 委派 B 的记录示例

| 动作 | Session | Turn | parent_turn_id | Run |
| --- | --- | --- | --- | --- |
| 用户的输入派发给 A | S1 | T1 | 空 | R1 |
| A 委派 B | S2 | T2 | T1 | R2 |
| B 等待人工回答后恢复 | S2 | T2 | T1 | R3，类型为 `resume` |
| B 交付，A 从工具等待中恢复 | S1 | T1 | 空 | R1 新增一次 Execution |
| A 显式发起独立任务 | S3 | T3 | 空 | R4 |
| T1 结束后派发 S1 的下一个输入 | S1 | T4 | 空 | R5 |

`subagent_session_relation` 保存会话间的关系，`parent_turn_id` 指明具体哪一轮委派了任务，`created_by_run_id` 记录具体发起的 Run。即使 R4 可追溯至 R1，停止 T1 也保留独立的 T3。

### 后续接入方案

1. [用户请求](../../../../backend/service/agent_run_request_service.py)沿用 `agent_run_request` 和输入消息。排队、被拒绝或派发前撤回的输入没有 Turn。[派发](../../../../backend/database/repositories/agent_run_request_queue_repository.py)在会话锁下把 Turn、首个 Run、输入绑定与请求更新放入同一保存点，冲突时一起回滚。重试同一请求返回已有记录。
2. [内部委派](../../../../backend/service/subagent_service.py)在创建子会话的事务中创建子 Turn 和首个 Run。父 Turn 可以有多个并行子 Turn。等待条件另行记录，委派关系本身不会让发起方立即挂起。
3. A 等 B 时，若 B 仍在执行，A 的 Run 可以挂起，T1 保持 `running`。若 T2 需要审批且 T1 没有其他可继续推进的分支，两轮都可以处于 `waiting`。人工回答在 T2 下新建 [resume Run](../../../../backend/service/agent_run_service.py)。A 等待 T2 的最终结果，R2 的 `interrupted` 仅结束这次 Run。
4. 用户停止时传入点击时的 Turn ID。服务校验会话归属，沿 `parent_turn_id` 查找后代，从上至下锁定相关 Turn，再锁 Run。未结束轮次进入 `cancel_requested`。关闭等待并通知执行者，全部执行结束后逐层写入 `cancelled`。停止子轮时保留其兄弟和父轮，由调用方处理取消结果。
5. 委派、领取、恢复与提交结果按同一顺序校验祖先和本轮的状态。已结束的轮次保留结果，迟到的回答和旧 Job 无法重开任务。停止后保留排队输入并按[队列规则](../../../../backend/service/agent_run_request_queue_service.py)暂停。继续后才为下一条输入新建 Turn。

## 替代方案

跨会话共用一个 Turn 会混淆两边的审批、恢复与终态，也难以对每个子会话单独执行唯一性约束。仅靠会话关系查找后代则可能把同一会话里的其他历史轮次一起取消。

## 核心验收场景

- [表结构与迁移测试](../../../../test/test_agent_run_execution_schema.py)覆盖同一会话的并发限制、父子轮次、跨会话误绑、人工恢复及旧 Run 和 Execution 的保留。
- 后续接入时验证同一输入重复提交只创建一轮，子轮中断后恢复仍然只向调用方交付一次结果。
- 停止 T1 时，T2 随之停止，T3 继续运行。上一轮的重复停止即使在 T4 启动后到达，也只影响原任务及其后代。
