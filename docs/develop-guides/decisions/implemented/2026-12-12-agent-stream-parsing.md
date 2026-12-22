# Agent 事件解析边界

状态：implemented
类型：simplification
Owner：Agent 执行与会话服务

## 问题

同一条图事件在 Agent 和会话服务各拆解一次。工具参数分片、子图状态或审计字段变化时，
两个入口需要同时理解 LangGraph 和前端协议。

## 决策

[BaseAgent](../../../../backend/agents/base_agent.py) 原样转发聊天和恢复的 v3 事件。
正常耗尽后返回一个携带快照的 `AgentStreamEnd`，保留
[请求配置与模型标识边界](2026-11-27-request-model-config.md)约定的结束标志。
单独调用 `stream_messages` 时保留图返回的消息和元数据。

[执行服务](../../../../backend/agents/services/execution.py) 将事件流交给
[同一个解析函数](../../../../backend/agents/services/agent_stream.py)，传入审计器和待办保存回调。
解析函数区分根图与子图、关联模型消息和工具调用，按需产生已有的前端更新。
执行服务负责请求标识、编码、中断和异常收尾，持久化交给[检查点消息转换](../../../../backend/agents/services/checkpoint_messages.py)与[轮次结算](2026-12-22-turn-resources.md)。

## 替代方案

在 Agent 内筛选事件会让其他消费者失去原始信息。聊天和恢复各自解析会重复工具与审计逻辑。
引入另一套通用事件类型会增加映射和维护成本。

## 后果

直接消费 Agent 的 Python 调用方读取原始事件或复用解析函数。前端流协议和数据库结构保持原样。
流抛错或取消时，解析结果保留最近开始的模型消息正文，供执行服务保存。
并行子图的正文按命名空间和模型运行标识区分。缺少最终快照的流不能判为成功。
回读快照失败时保留原始流错误，并继续用当前 Run 和 Worker 身份尝试保存正文。
进程退出会丢失尚未持久化的片段。

## 验证

[原始流与跟踪配置](../../../../test/unit/test_langfuse_execution_config.py)、
[解析与工具调用](../../../../test/unit/test_agent_stream.py)、
[会话中断和部分输出](../../../../test/unit/test_thread_stream_events.py)、
[恢复执行](../../../../test/integration/test_agent_run_interrupt_resume.py)。
