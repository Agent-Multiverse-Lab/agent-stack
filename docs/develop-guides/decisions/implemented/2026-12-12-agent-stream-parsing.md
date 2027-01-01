# Agent 事件解析边界

状态：implemented
类型：simplification
Owner：Agent 执行与会话服务

## 问题

聊天和恢复的调用方曾同时接收图事件字典和结束元组。模型审计从元数据中还原事件来源，
工具审计从前端事件中读取来源。修改分片或传输格式时，两处审计容易与用户看到的内容出现差异。

## 决策

[BaseAgent](../../../../backend/services/agent_service/base_agent.py) 为聊天和恢复调用同一条 LangGraph v3 事件流。
两个入口只产出 [AgentStreamMessage](../../../../backend/services/agent_service/stream_message.py)。
消息保留命名空间、图内序号、毫秒时间戳、事件 ID 和中断信息。业务 Run 在跟踪元数据中使用
`s2c_run_id`，让 LangGraph 保留自己的 `run_id`。[AgentSessionEventType](../../../../backend/services/agent_service/event_types.py) 定义事件名称。
调用方读取 `message.type` 区分事件，`message.payload` 提供具体数据。只有图边界解析 LangGraph 的
`method`、`event` 和分片字段，未声明的事件留在图内。

| 载荷 | 含义 |
| --- | --- |
| `ModelEvent` | 模型调用的开始、正文或推理增量、完整内容块、结束与用量 |
| `ToolEvent` | 工具开始、进度和结果。返回 `Command` 时只提取本次调用的 `ToolMessage` |
| `GraphEvent` | 图状态、任务和自定义事件等。执行服务只发布允许的内容 |
| `AgentCheckpoint` | 图正常耗尽后读取一次的[最终快照](2026-11-27-request-model-config.md)，没有图内序号 |

内置图的[工具中间件](../../../../backend/services/agent_service/middlewares/tool_lifecycle.py)包住重试、结果裁剪和校验。
按命名空间和调用 ID 保留首次真实开始与执行进度，屏蔽每次尝试的内部结局。最外层返回值通过
`custom` 进入同一条图流，转成 `tools` 事件时保留序号、时间和命名空间。直接返回的
`tool-result` 只有结果审计，开始时间和耗时留空。中断按异常类型通知，最终状态由 Run 结算。
未接入中间件的工具仍使用原生事件。

[执行服务](../../../../backend/services/agent_service/execution/runner.py) 将事件流交给
[同一个解析函数](../../../../backend/services/agent_service/execution/agent_stream.py)，传入审计器和待办保存回调。
解析函数在审计前过滤其他会话的模型消息，按命名空间与模型调用关联正文、推理和完整工具参数。
对有图内序号和时间的模型、工具消息，解析函数先把同一条消息交给本次 Run 的
[MessageAuditCollector](../../../../backend/services/agent_service/execution/message_audit.py)，再生成会话更新。
审计器复用一次归属校验，模型按命名空间和来源聚合，工具按调用 ID 计时。每次开始和结束各用短事务，
增量期间只更新内存。发生取消时，工具活动不会覆盖最近开始的模型调用 ID。
根图待办有变化时先持久化再通知。
压缩进度只公开状态，私有路径、异常原文和未知自定义事件留在图内。

执行服务将带请求和会话标识的字典直接交给 [Worker](../../../../backend/worker/jobs/agent_run.py)。
[Worker 缓冲](../../../../backend/worker/stream.py)只合并同一会话、命名空间、模型消息、内容块和事件类型的相邻增量。
合并后保留首条的 `seq`，用 `last_seq` 标识末条。类型或来源变化时先发出上一段。
Worker 只向本次 Run 所属会话投递。
[Redis Stream](../../../../backend/infrastructure/queue/agent_runs.py) 负责序列化与分配传输序号，
[会话订阅](../../../../backend/services/agent_service/execution/runs.py)按 Redis 游标续传 SSE。
检查点只参与[消息转换](../../../../backend/services/agent_service/execution/checkpoint_messages.py)和[轮次结算](2026-12-22-turn-resources.md)，提交成功后才发布等待或完成通知。

### 会话订阅

SSE 的 `event` 和 JSON 的 `type` 使用同一名称。[前端事件清单](../../../../frontend/src/api/agent-session-events.ts)只含可公开的类型。
模型开始、模型结束、普通内容块结束与快照只供内部消费。持久化完成后由实际结算结果决定执行段终态。
同一轮可能跨多个 Run，`yielded` 通过 `next_run_id` 指向下一段。

| 事件 | 数据 |
| --- | --- |
| `agent.session.turn.output_text.delta` 和 `agent.session.turn.reasoning.delta` | `message_id`、`index`、`delta` |
| `agent.session.turn.output_text.snapshot` | Redis 缺失时用数据库的 `text` 替换同一 `message_id` 的正文 |
| `agent.session.turn.tool_call.added` | 完整的 `tool_call_id`、`name` 和 `args` |
| `agent.session.turn.tool.started` 和 `agent.session.turn.tool.output.delta` | 工具输入或进度，由 `tool_call_id` 关联 |
| `agent.session.turn.tool.finished`、`agent.session.turn.tool.result` 和 `agent.session.turn.tool.error` | 实际执行结果、短路结果或异常通知 |
| `agent.session.state.updated` 和 `agent.session.turn.task.updated` | 根图待办或图任务数据 |
| `agent.session.turn.context_compression.*` | 只按类型区分开始、完成和失败 |
| `agent.session.turn.interaction.required` | 等待用户响应的交互内容 |
| `agent.session.turn.started`、`completed`、`failed`、`cancelled`、`interrupted` 和 `yielded` | 执行段状态，后五种使用相同的 `agent.session.turn.` 前缀 |

## 替代方案

用通用的 `messages` 或 `custom` 封装会把类型判断推给每个消费者。显式类型增加了前后端共同维护的名称数量，
同时允许消费者按事件直接订阅和处理，避免从多个嵌套字段推断增量含义。


保留两个审计入口会让模型审计依赖前端元数据、工具审计依赖已转换的展示状态。共用消息类型后，两者共享顺序和来源，仍由独立仓储处理各自的持久化规则。

直接发布原生工具结束事件会把重试中的失败或校验前的结果当作最终输出。统一过滤所有工具结束事件又会丢失外部图的结果，因此仅在中间件标记的调用内替换结局。
执行服务与 Worker 位于同一进程，逐条编码和解析 JSON 增加开销，还可能把解析失败的消息静默丢弃。

## 后果

直接消费 Agent 的 Python 调用方改为读取 `AgentStreamMessage`。删除旧的 `stream_messages()` 入口、
原始事件和元组混合输出以及 v2 分片解析。执行服务的 Python 消费者继续读取会话更新字典。
数据库结构不变。会话流使用扁平的 `agent.session.*` 事件。前后端需要一起升级，旧事件回放无法再按旧字段解析。
输入请求排队通知仍走独立的请求流。
消费者提前退出时，Worker 和执行服务逐层关闭生成器，图停止后再交还运行资源。
流抛错或取消时，解析结果保留最近开始的模型消息正文，供执行服务保存。
并行子图的正文按命名空间和模型运行标识区分。缺少最终快照的流不能判为成功。
回读快照失败时保留原始流错误，并继续用当前 Run 和 Worker 身份尝试保存正文。
进程退出会丢失尚未持久化的片段。

## 验证

[真实图的重试、中断与关闭](../../../../test/integration/agent/test_agent_graph_events.py)、
[工具结果与审计](../../../../test/integration/agent/test_message_audit.py)、
[消息封装与跟踪配置](../../../../test/unit/agent/test_langfuse_execution_config.py)、
[解析与工具调用](../../../../test/unit/agent/test_agent_stream.py)、
[会话事件投影与部分正文](../../../../test/unit/agent/test_thread_stream_events.py)、
[中断恢复与输出保存](../../../../test/integration/services/test_worker_recovery.py)。
