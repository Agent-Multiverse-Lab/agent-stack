# 请求配置与模型标识边界

状态：implemented
类型：architecture
Owner：请求 Service、数据库模型、Agent Context 与模型构造

## 问题

请求选型需要从接收到执行保持一致，排队期间的会话切模不应改变已接收请求。
模型组合引用属于业务配置，供应商和纯模型 ID 属于构造边界。

## 决策

- 创建会话时，`AgentSession.config_snapshot` 保存角色配置及 Context 的可配置字段默认值，排除运行身份、目录绑定与租约。后端标识与会话一同冻结。创建和更新会话时，客户端通过 `config_snapshot` 指定模型、技能选择与预加载项。响应只返回这三项，知识库范围等业务元数据仍在 `metadata`。
- 单次输入的选项只覆盖本次执行。变更会话默认值需显式更新会话，服务端在行锁内合并指定字段，审批授权只在当前轮次及允许的同范围协作内生效。
- 首次接收时，服务端复制会话配置，将本次选定的 `model_spec`、`skills`、`preload_skills`、`tool_approval_mode` 一并写入
  `AgentInput.agent_request_config.config_snapshot`。技能选择为 null 表示按可用清单解析，空数组关闭披露。
  排队和幂等重试复用首次配置，派发时复制到 `AgentRun.run_metadata.config_snapshot`。
- 转向和恢复沿用前一执行段的模型、上下文和技能选择。提升排队消息为转向时，后继 Run 使用前段配置，输入保留接收时的快照。
  只有接续同一轮时，转向才继承前段的审批授权。
  新建同角色协作会话沿用发起 Run 的上下文。显式指定其他角色时使用该角色的配置，向已有会话发送消息时使用目标会话自己的配置。
- Worker 以 Run 快照和本次运行身份构造 Context，仍按当前用户校验会话归属、角色绑定与资源可用性。
  同一次执行的流输出、中断检查和消息持久化共用这份 Context 和同一张图。
  缺少运行配置或后端标识不匹配时拒绝执行。运行中继续核验[身份与资源授权](2026-12-19-skill-context.md)。
- Worker 首次准备时在有效租约内写入 `run_metadata.manifest` 与 `manifest_fingerprint`。清单包含执行类型、角色与后端、模型、审批模式、解析出的工具与 MCP 服务名称、Skill 摘要、摘要限制、模型重试次数、配置摘要和代码版本。
  构图复用同一份已解析的工具。清单只公开资源标识和摘要给内部执行服务，正文、路径和凭据不写入清单。
- 对键排序后的紧凑 JSON 计算 SHA-256。重试时重新核权并比对清单和指纹，变化时拒绝执行且保留原始记录。新 Run 单独准备。Worker 从 `AGENT_STACK_CODE_REVISION` 读取部署版本，未设置时记录 `unresolved`，此时无法单靠版本字段识别代码变化。
- 聊天和恢复事件流以载荷为 `AgentCheckpoint` 的 [AgentStreamMessage](2026-12-12-agent-stream-parsing.md) 结束。Thread 服务使用这个快照判断中断并保存消息。
  流在发送结束标志前异常退出或被取消时，服务读取最近的 checkpoint 保存部分输出。
- Context 保留 `model`，值为模型 ID；独立 `provider_id` 参与供应商查询和模型构造。
- [迁移 0004](../../../../migrate/versions/0004_agent_config_snapshot.py) 将会话元数据中的模型和后端标识移入快照。仅缺失会话快照时读取角色模板，已有空对象保持独立。输入和 Run 已冻结的选项优先，迁移后清除旧键。

## 替代方案

独立模型列无法承载后续请求配置；派发时取会话模型无法保持首次接收配置。
新旧键兼容读取延长双重事实源，因此采用一次性切换。

## 后果

旧客户端仅用请求 ID 重试时仍复用首次配置。携带幂等键后，模型或正文变化会触发冲突。详见[轮次与输入回执](2026-12-22-turn-resources.md)。
恢复与子 Agent 保持继承规则，同名模型按供应商区分；响应和历史读取新键。
客户端需要随服务端一起升级。发布前停写并备份，停止旧消费者，统一运行 [app-init](../../../../backend/bootstrap/app.py) 后再恢复派发。合并字段会丢失重复值，回退需要恢复备份。
每条输入和执行段各自保存一份配置副本，换取排队与接续期间的配置一致性。消息、附件、调度信息与完整运行清单保留。
仅有技能证据的旧 Run 在清单中保留原技能记录，缺少完整指纹时拒绝原地重试。

## 验证

[数据库升级测试](../../../../test/integration/services/test_database_baseline.py)核对空快照与缺失快照、历史模型优先级、旧审批字段和执行清单。
[清单测试](../../../../test/unit/agent/test_run_manifest.py)验证稳定指纹和资源边界，[Worker 恢复](../../../../test/integration/services/test_worker_recovery.py)覆盖重试与不完整清单的拒绝路径。
[队列派发](../../../../test/integration/services/test_agent_run_request_dispatch.py)覆盖排队期间修改配置及重试。
[轮次接续](../../../../test/integration/agent/test_turn_service.py)与[协作委派](../../../../test/integration/agent/test_collaboration_model_binding.py)验证配置继承和审批边界。
验证入口：[请求接收](../../../../test/integration/agent/test_agent_run_request_service.py)、[运行时派发](../../../../test/integration/agent/test_request_dispatch_runtime.py)、[Agent 构造](../../../../test/integration/agent/test_agent_construction.py)、[前端请求](../../../../frontend/src/api/agent-run.test.ts)。
