# 请求配置与模型标识边界

状态：implemented
类型：architecture
Owner：请求 Service、数据库模型、Agent Context 与模型构造

## 问题

请求选型需要从接收到执行保持一致，排队期间的会话切模不应改变已接收请求。
模型组合引用属于业务配置，供应商和纯模型 ID 属于构造边界。

## 决策

- 会话绑定和 Run 配置继续保存在现有 JSON 中，模型键统一为 `model_spec`。
- Request 的 `agent_request_config` JSON 在首次接收时保存解析后的模型标识。
  普通排队与派发沿用首次冻结的配置。转向接续时沿用当前执行段的模型。
- 恢复继承父 Run；子角色指定模型优先，否则继承父 Run。
- Worker 按当前用户和线程读取会话，校验 Run 的角色与会话绑定一致。恢复入口缺少角色时沿用该会话的角色。
- Worker 开始执行时读取 SQL 角色配置，将它与 Run 身份、模型快照合成该角色的 Context。
  同一次执行的流输出、中断检查和消息持久化共用这份 Context 和同一张图，
  首次接收请求时冻结的配置范围仍是模型。
- 聊天和恢复事件流以 载荷为 `AgentCheckpoint` 的 [AgentStreamMessage](2026-12-12-agent-stream-parsing.md) 结束。Thread 服务使用这个快照判断中断并保存消息。
  流在发送结束标志前异常退出或被取消时，服务读取最近的 checkpoint 保存部分输出。
- Context 保留 `model`，值为模型 ID；独立 `provider_id` 参与供应商查询和模型构造。
- 旧 JSON 模型键一次性迁移。无新配置的旧 Request 清理，关联的未执行排队输入取消；
  会话、Run 和历史执行消息保留。运行时只读取新字段。

## 替代方案

独立模型列无法承载后续请求配置；派发时取会话模型无法保持首次接收配置。
新旧键兼容读取延长双重事实源，因此采用一次性切换。

## 后果

旧客户端仅用请求 ID 重试时仍复用首次配置。携带幂等键后，模型或正文变化会触发冲突。详见[轮次与输入回执](2026-12-22-turn-resources.md)。
恢复与子 Agent 保持继承规则，同名模型按供应商区分；响应和历史读取新键。
旧格式输入明确报错，配置迁移以 Alembic revision `0036_request_model_spec` 为切换点。
请求配置为后续运行参数提供持久化位置，目前包含模型标识，工具审批功能不随此决定启用。

## 验证

已执行 Python 源码语法解析、`git diff --check` 和本地开发库迁移前后数据核对。
本地开发库已应用 `0036_request_model_spec`；会话、Run、消息和附件总数保持不变。
配套测试覆盖请求配置冻结、排队派发、恢复与子 Agent 模型继承，以及前端请求字段与模型展示。
验证入口：[请求接收](../../../../test/integration/agent/test_agent_run_request_service.py)、[运行时派发](../../../../test/integration/agent/test_request_dispatch_runtime.py)、[Agent 构造](../../../../test/integration/agent/test_agent_construction.py)、[前端请求](../../../../frontend/src/api/agent-run.test.ts)。
