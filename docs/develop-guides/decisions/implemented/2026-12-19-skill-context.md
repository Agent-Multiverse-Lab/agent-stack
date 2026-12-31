# 按 Run 解析技能并向模型提供指令

状态：implemented
类型：feature
Owner：聊天输入、Agent Worker、Skill Service

## 问题

前端可以查询当前 Agent 的技能，也能在消息中引用技能。排队、恢复和子 Agent 使用不同的执行上下文。
从旧 checkpoint 复用目录可能继续展示已撤权的内容。客户端提供的描述、路径和正文也不能作为授权依据。

## 决策

- 聊天页查询当前 Agent 的技能供用户提及。发送消息时只将显式 `@skill` 引用放入 `options.preload_skills`，避免每次发送覆盖会话默认值。
- `options.skills` 缺省继承会话选择，null 表示按执行时可用清单解析，空数组关闭披露。接收时将选择保存在[配置快照](2026-11-27-request-model-config.md)中。转向和恢复继承前段选择。
- Worker 构图前按当前用户、Agent 绑定、启用状态及访问权限解析。子 Agent 使用自己的清单。
  文件工具和命令沙箱共用[按用户与角色授权的只读视图](2026-12-14-agent-skills.md)，
  同一角色的并发请求不会因彼此的选择而增删文件。文件工具对技能路径另行核对本次选择和当前修订。
- 在视图发布锁内生成本轮 Context。内置、个人和共享技能分组展示名称、描述与只读路径。
  模型通过 `read_file` 按需读取。只预加载本轮已选且可读的根级 `SKILL.md`，合计最多 32 KiB。
  [技能清单](../../../../backend/services/extension_service/skills/package.py)通过 `tool_dependencies`、`mcp_dependencies`、`skill_dependencies` 声明工具、服务和其他技能。依赖按声明顺序展开，循环去重。整组超出预算时保留按需读取入口。
- [SkillMiddleware](../../../../backend/services/agent_service/middlewares/skill_middleware.py) 激活实际预加载的技能。后续成功读取根清单会激活对应技能。失败、空结果和读取附件均不激活。图状态只记录当前运行范围和已读取的标识，并行读取合并去重。新运行范围忽略旧激活记录。
- [AuthorizationMiddleware](../../../../backend/services/agent_service/middlewares/authorization.py) 在每次模型请求、重试、模型返回和工具执行时核对账号、会话、角色与租约。摘要请求发出前同样复核。应用终端身份还需所属应用、成员和所有者有效。身份失效时终止执行。
- 模型只看到已注册且当前允许的工具。工具节点独立核对工具实例、MCP 来源和技能路径，拒绝越权的直接调用。角色收紧配置立即缩小范围。技能依赖只能开放既有权限内的能力，缺失或撤销依赖会使对应激活失效。
- Worker 在首次准备时持有效租约将实际选中的技能按顺序写入[运行清单](2026-11-27-request-model-config.md)的 `resources.skills`。
  每项记录标识、来源、声明版本、修订和包摘要。影响工具可用性的依赖名称同时纳入指纹，即使声明依赖的技能未被选中。内置目录按发布副本的文件路径与内容计算摘要，只有实际预加载的正文才有额外摘要。
  空数组表示已经准备但没有可披露的技能。客户端不能提交执行快照，公开响应和事件不返回它。
- 同一个 Run 重试时重新解析权限与内容，与首次记录逐项核对。清单、修订或内容变化时停止重试，保留原始记录。
  转向、恢复和委派生成新 Run，构图前按各自的身份与权限生成新快照。
- 每次模型请求检查视图中的清单是否仍在，安装包匹配修订，内置包匹配文件树摘要。失效项不再注入。
  激活状态不保存技能正文或授权凭据。已经发给模型的内容和历史工具结果无法追溯撤回。

## 替代方案

直接转发客户端提供的路径或正文会绕开服务端的来源判断。每次模型请求扫描全部清单会重复解析正文，
也难以区分同一挂载下的个人包和共享包。仅过滤模型工具列表无法防止旧检查点和直接工具调用绕过限制。每轮创建独立挂载会改变现有沙箱复用和撤权机制。

## 后果

每次调用需要额外查询当前权限。模型看到工具后到实际调用之间仍可能撤权，工具拒绝时返回错误结果。配置升级与旧执行的重试规则见[配置迁移](2026-11-27-request-model-config.md)。
只记录摘要能避免重复存储指令和附件，代价是无法从 Run 还原旧文件。重试发现变化时，需要发起新的 Run 才能使用更新后的技能。

## 验证

- [撤权、模型重试与直接调用](../../../../test/integration/agent/test_authorization.py)
- [选择、权限、预加载、文件工具及子 Agent 多轮调用](../../../../test/integration/extension/test_skills.py)
- [请求落库和派发](../../../../test/integration/agent/test_agent_run_request_service.py)、[恢复时的技能继承](../../../../test/integration/services/test_worker_recovery.py)
- [Worker 租约、同一 Run 重试和恢复时的快照](../../../../test/integration/services/test_worker_recovery.py)
- [前端请求与引用](../../../../frontend/src/pages/chat/hooks/useAgentRun.test.tsx)
