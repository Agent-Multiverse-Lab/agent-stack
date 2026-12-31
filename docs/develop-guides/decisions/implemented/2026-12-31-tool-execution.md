# 工具执行由当前 Run 的审计消息记录

状态：implemented
类型：simplification
Owner：Agent 运行、会话历史和业务库迁移

## 问题

模型提供的 `tool_call_id` 可在不同用户、会话和轮次重复。原先的工具审计按 Run 隔离，
但检查点另按调用编号全表更新 `tool_call`。即使两个请求都通过了各自的会话鉴权，后写入的结果也可能覆盖前者。
聊天历史优先展示审计消息，容易掩盖旧表中的错误。
在同一 Run 内也可能复用编号。例如用户拒绝 `execute(call_0)` 后，下一条模型消息用 `call_0`
调用计算器。只按 Run 和编号查找会把拒绝与成功绑定到同一条记录，导致最终回答无法保存。

## 决策

- 模型消息的 `msg_metadata.tool_calls` 按顺序保留声明的编号、名称和参数。声明本身不证明工具已经执行。
- [工具审计](../../../../backend/services/agent_service/repositories/tool_message_audit_repository.py)在当前 Run 的租约下写入角色为 `tool` 的 `tool_audit` 消息。
  每条工具记录由执行 Run、`operation_id` 中的原始调用编号和 `msg_metadata.source_model_message_id` 中的模型消息主键共同确定。
  结果存入 `msg_metadata.output`，工具消息正文留空。模型用量继续按操作取最新一条。
- [流式审计](../../../../backend/services/agent_service/execution/message_audit.py)按图命名空间记录当前声明。
  新声明可以复用已结束的编号。来自先前声明的迟到事件不能结束新调用，同一条声明中的重复编号和无法区分的并发调用会被拒绝。
  终态重放只接受相同结果。缺少来源且存在多条匹配记录时，不猜测归属。
- 恢复时从当前等待点最近的模型消息取尚未返回的调用，只允许沿显式的 `resume` 父链引用同一用户、会话、智能体和轮次的中断执行。
  审批决定按操作顺序和参数核对。图返回拒绝消息时立即记录，在后续工具和回答之前展示，不虚构开始时间。
- 裸工具异常也可能表示图等待。只有声明与调用编号都匹配、并已返回错误消息的执行才判为失败。
  [检查点结算](../../../../backend/services/agent_service/execution/checkpoint_messages.py)补齐未观察到的结果。
  另一个工具触发中断不会抹去先前的错误。部分快照不会单独裁决待定异常。
- [聊天历史](../../../../backend/services/agent_service/sessions/public_items.py)按执行消息展示卡片。
  翻页在库内比较时间和消息主键。实时卡片按声明区分同号工具，避免继承旧结果或被后续提问隐藏。
  [历史查询](../../../../backend/services/agent_service/repositories/thread_messages.py)排除含工具声明的正文。
  显式要求工具摘要时，只有来源吻合且整条声明均在允许范围内的工具可返回名称和状态。

## 替代方案

给旧表增加消息与调用编号的联合键能解决跨消息覆盖，但仍要在审批恢复、取消、重放和分页时维护两份结果。
只加用户和会话过滤无法区分同一会话内多次复用的编号。对所有角色施加唯一约束则会破坏已有的模型用量记录。
在最终回答落库后再补写拒绝项会颠倒分页顺序。选用图实际返回拒绝结果的时刻写入，避免额外维护一套排序规则。

## 后果

[迁移 0005](../../../../migrate/versions/0005_tool_execution.py)先检查重复工具执行键，再补回缺失的模型声明、转换审计输出并删除旧表。
旧表的状态和结果可能已经被覆盖，无法可靠恢复。保留原有审计，无法确认归属的历史记录不关联声明，也不进入工具摘要。
[迁移 0006](../../../../migrate/versions/0006_tool_declaration.py)只替换唯一索引，缺失来源的历史记录继续按 Run 和编号唯一。
同号异源记录存在时，数据库会拒绝恢复旧索引。已有记录的写入顺序保持原样。
升级需[停写并备份](../../development.md#数据库迁移)。旧进程不能继续读写新库，跨过 0005 回退需要恢复备份和对应代码。

## 验证

- [跨用户和跨轮回放、提问与混合审批](../../../../test/integration/agent/test_tool_result_isolation.py)核对实际执行、来源、原始输出和用户可见正文。
- [真实 Worker 回放](../../../../test/e2e/api/test_worker_replay.py)覆盖拒绝后复用编号、幂等重试和单条分页。
- [审计事件](../../../../test/integration/agent/test_message_audit.py)和[检查点](../../../../test/integration/agent/test_thread_message_persistence.py)覆盖中断、重放和错误归属。
- [历史查询](../../../../test/integration/services/test_thread_messages.py)覆盖分页、锚点与混合私有工具的可见范围。
- [数据库升级](../../../../test/integration/services/test_database_baseline.py)验证空库、旧库、歧义来源、冲突回滚和备份恢复要求。
