# 会话工具调用审批

状态：implemented
类型：feature
Owner：会话输入、执行图与人工等待点

## 问题

执行命令和写入项目外文件会产生副作用。运行可能在排队、协作、运行段切换或页面重载后才真正进入工具节点。只在客户端确认，或在工具调用返回后拦截，都无法保证用户审阅的参数与实际调用一致。

## 决策

会话输入支持 `options.tool_approval_mode`。缺省或 `default` 需要审批，`always_trust` 跳过下述人工审批。浏览器只在当前打开的会话中记住显式选择。排队和运行沿用输入快照，恢复和同一轮的转向继承原策略。同一协作树且工作目录相同的子任务可继承本轮信任，独立根会话和跨树委派回到默认审批。

两个内置执行图都装配[工具审批中间件](../../../../backend/services/agent_service/middlewares/tool_approval.py)。模型生成工具请求后、工具节点调度前，集中审阅 `execute`、`write_file` 和 `edit_file`。只有已绑定项目目录且路径规范、落在 `/workspace/` 下的文件写入可免审。原有沙箱、只读目录、项目、会话和账户权限仍然生效。此策略不检查其他工具或 MCP 服务内部的副作用。

沿用已有 `human` 等待点与输入回执。事件和会话详情通过 `name=tool_approval` 区分工具审批。每个问题包含工具名、完整 JSON 参数文本及绑定操作顺序和参数的标识，接受 `approve` 或 `reject`。恢复接口在会话、轮次和来源运行段的权限及状态校验后消费等待点。执行端根据真实 checkpoint 再校验答案集合，按原顺序构造决定。拒绝向模型返回工具未执行的结果，关闭弹窗则保留等待。

## 替代方案

单独的审批表和恢复接口会重复维护归属检查、幂等重试和取消清理。按用户全局长期记住信任会使其他项目继承此前的选择，因此采用当前打开会话的显式选择。

## 后果

旧请求使用默认审批，无需数据库迁移。没有交互客户端的任务触发敏感工具时会等待用户回到会话。批量调用中的其他工具也要等到该批审批提交后才能运行。

## 验证

[离线执行图](../../../../test/integration/agent/test_tool_approval.py)验证真实文件写入、批次审批、拒绝和无效参数。[恢复请求](../../../../test/integration/agent/test_agent_run_interrupt_resume.py)验证审批权限，[Worker 恢复测试](../../../../test/integration/services/test_worker_recovery.py)验证审批策略继承。[弹窗测试](../../../../frontend/src/pages/chat/components/HumanApprovalModal.test.tsx)覆盖逐项确认、后台会话和关闭重开。
