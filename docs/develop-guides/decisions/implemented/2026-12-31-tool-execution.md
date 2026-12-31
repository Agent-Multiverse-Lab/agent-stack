# 工具执行由当前 Run 的审计消息记录

状态：implemented
类型：simplification
Owner：Agent 运行、会话历史和业务库迁移

## 问题

模型提供的 `tool_call_id` 可在不同用户、会话和轮次重复。原先的工具审计按 Run 隔离，
但检查点另按调用编号全表更新 `tool_call`。即使两个请求都通过了各自的会话鉴权，后写入的结果也可能覆盖前者。
聊天历史优先展示审计消息，容易掩盖旧表中的错误。

## 决策

- 模型消息的 `msg_metadata.tool_calls` 按顺序保留声明的编号、名称和参数。声明本身不证明工具已经执行。
- [工具审计](../../../../backend/services/agent_service/repositories/tool_message_audit_repository.py)在当前 Run 的租约下写入角色为 `tool` 的 `tool_audit` 消息。
  工具编号存入 `operation_id`，只在当前 Run 的工具消息中唯一。模型用量继续按操作取最新一条。
  `msg_metadata.source_model_message_id` 指向声明消息，结果存入 `msg_metadata.output`，工具消息正文留空。
- 普通调用匹配本段的声明。恢复仅能沿显式的 `resume` 父链引用同一用户、会话、智能体和轮次的中断执行。
  同段声明有歧义时拒绝绑定。重复的终态不能改写结果。
- [检查点结算](../../../../backend/services/agent_service/execution/checkpoint_messages.py)按当前等待点的操作顺序和参数定位审批拒绝项。
  拒绝项没有开始时间。仅有工具异常事件时，匹配声明的最终错误消息可以补全该次执行，部分快照和等待中断不裁决。
- [聊天历史](../../../../backend/services/agent_service/sessions/public_items.py)从审计还原正文和工具卡片。
  [历史查询](../../../../backend/services/agent_service/repositories/thread_messages.py)排除含工具声明的正文。
  显式要求工具摘要时，只有来源吻合且整条声明均在允许范围内的工具可返回名称和状态。

## 替代方案

给旧表增加消息与调用编号的联合键能解决跨消息覆盖，但仍要在审批恢复、取消、重放和分页时维护两份结果。
只加用户和会话过滤无法区分同一会话内多次复用的编号。对所有角色施加唯一约束则会破坏已有的模型用量记录。

## 后果

[迁移 0005](../../../../migrate/versions/0005_tool_execution.py)先检查重复工具执行键，再补回缺失的模型声明、转换审计输出并删除旧表。
旧表的状态和结果可能已经被覆盖，无法可靠恢复。保留原有审计，无法确认归属的历史记录不关联声明，也不进入工具摘要。
升级需[停写并备份](../../development.md#数据库迁移)。旧进程不能继续读写新库，回退需要恢复备份和对应代码。

## 验证

- [跨用户和跨轮回放、混合审批](../../../../test/integration/agent/test_tool_result_isolation.py)核对实际执行、来源、原始输出和用户可见正文。
- [审计事件](../../../../test/integration/agent/test_message_audit.py)和[检查点](../../../../test/integration/agent/test_thread_message_persistence.py)覆盖中断、重放和错误归属。
- [历史查询](../../../../test/integration/services/test_thread_messages.py)覆盖分页、锚点与混合私有工具的可见范围。
- [数据库升级](../../../../test/integration/services/test_database_baseline.py)验证空库、旧库、歧义来源、冲突回滚和备份恢复要求。
