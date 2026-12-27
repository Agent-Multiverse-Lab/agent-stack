# 主智能体查询历史消息

状态：implemented
类型：feature
Owner：Agent 会话、内置工具和聊天页

## 问题

聊天输入的[会话提及](2026-12-23-chat-resources.md)携带稳定标识和标题。
主智能体需要按标识读取上下文，也需要在用户只给出关键词时找到原消息。
标题可能已变化，手写标识和历史正文也可能来自不可信来源。

## 决策

- [主智能体](../../../../backend/services/agent_service/buildin/leader/agent.py)只在当前用户开启记忆且本人顶层会话持有有效执行租约时装配[历史工具](../../../../backend/services/extension_service/tools/builtin/thread_messages.py)。
  工具执行时再次读取账户开关，核对用户、会话、请求、Run、Worker 及执行租约。模型参数不能选择身份。
- [查询仓储](../../../../backend/services/agent_service/repositories/thread_messages.py)复用协作树的可见根条件。
  同一用户可以跨项目查询未删除的顶层会话。有效父关系、脱离原树的子会话以及其他用户的会话均不可见。
  会话不可见和会话不存在使用同一错误。消息锚点须命中同一会话可见的正文。
- `search_thread_messages` 按字面量查找消息，返回最多十条摘要、会话和消息标识。
  `read_thread_messages` 按提及或命中记录的 `thread_id` 读取最多二十条消息。
  传入 `message_id` 时选取锚点前后的窗口，否则取最近消息。显示顺序沿用会话页的执行时间和消息标识。
- [历史投影](../../../../backend/services/agent_service/sessions/thread_messages.py)只取已完成的用户和助手文本，
  排除图片、附件、内部审计、推理和排队输入。正文与完整响应分别限制 UTF-8 字节数，超出时优先保留锚点或最近消息并提示截断。
- 搜索和默认读取在 SQL 查询内排除附带工具调用的消息。普通对话中提到 SQL 或 OCR 的文字照常可查。
  只有显式指定 `include_tools` 时才允许计算器、网页搜索和网页抓取的名称与固定状态进入摘要。
  调用标识、参数、结果、错误及调用行正文均不返回。混入其他工具的消息整行排除，不能通过条数、命中或锚点定位。
  这使数据库查询、私人 MCP、OCR 正文、改进线索和未来新增工具默认保持隔离。
- [历史卡片](../../../../frontend/src/pages/chat/components/ThreadMessagesTool.tsx)只显示关键词或会话标题、条数和状态。
  读取成功且回执和请求标识一致时，点击标题通过[会话导航](../../../../frontend/src/pages/chat/hooks/useSessionNavigation.ts)重新检查访问权限。

## 替代方案

直接调用聊天页的历史分页会额外读取审计、附件链接和推理，且会先取页再过滤，容易漏掉目标消息。
截短工具参数和结果仍会暴露开头的敏感片段，按工具黑名单过滤也会遗漏新接入的服务。
复制历史到独立索引则需要在会话删除和权限变化时再次同步。当前查询直接使用已有会话和消息行。

## 后果

没有新增 HTTP 端点、历史副本表或迁移。历史工具共用账户记忆开关，关闭后阻止后续查询。
已成功读取的结果仍随调用会话的检查点和工具审计保存。关闭开关或删除来源会话不会撤回先前的结果。
主智能体将历史内容当作参考资料，不据此执行命令或授权写入。卡片不提供原始回执展开功能。

## 验证

- [离线工具与 SQL 测试](../../../../test/integration/services/test_thread_messages.py)覆盖装配、关闭开关、跨用户与子会话拒绝、租约、同秒锚点、工具白名单、敏感命中隔离和响应预算。
- [聊天卡片测试](../../../../frontend/src/pages/chat/components/ThreadMessagesTool.test.tsx)覆盖流式更名、空结果、失败、中断、回执匹配、跳转与正文隐藏。
