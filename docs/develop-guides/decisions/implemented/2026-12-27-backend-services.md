# 后端业务服务边界

状态：implemented
类型：architecture
Owner：后端业务服务、HTTP 接入与执行进程

## 问题

会话、项目、附件与定时计划共同维护对话状态。知识导入、任务领取和文档发布共享文件修订与任务租约。按技术层集中放置业务代码和仓储，会让一次业务操作的规则分散在多个目录中。

## 决策

[服务目录](../../../../backend/services/)以业务能力划分 Python 包。服务可在 API 和 Worker 中复用，通过包入口或公开模块调用。同一服务的仓储由该服务维护。

- Agent 管理会话、轮次、执行与协作。[项目删除](../../../../backend/services/agent_service/projects.py)检查未完成轮次和排队请求。聊天附件随消息绑定。[定时触发](../../../../backend/services/agent_service/schedules.py)沿用会话输入的事务与回执。
- Knowledge 管理知识库、文档、检索、图谱和评估。[任务处理](../../../../backend/services/knowledge_service/task_execution.py)与知识操作使用同一套租约和修订规则。[消费者](../../../../backend/worker/task_worker.py)负责进程生命周期与轮询。
- Extension 按工具、Skill 和 MCP 组织扩展。内置检索工具通过 Knowledge 的 `agent_search` 校验会话选库和访问权限。
- Model 统一提供模型选型与客户端构建。Agent 和 Knowledge 使用相同的模型目录。
- Workspace 管理目录与文件。会话和项目归属由 Agent 的 `resolve_workdir` 校验。附件另存后形成独立的工作区文件。
- Identity 负责注册、认证、账号状态和平台角色。HTTP 层映射错误，各业务服务继续校验资源归属。

[共享基础设施](../../../../backend/infrastructure/)提供数据库会话与 ORM 注册表、对象存储、队列和追踪。[沙箱](../../../../backend/sandbox/)通过原有独立队列消费命令，保留执行权限隔离。

## 替代方案

- 按技术层集中所有业务操作和仓储，查找同类代码方便，但项目、消息和轮次等关联规则需要跨目录维护。
- 为每个业务包建立独立进程，可以分别部署，但要为当前共用事务的写入设计跨进程一致性和失败补偿机制。

## 后果

内部 Python 调用方使用新的导入路径。HTTP 接口、数据库表、事务提交点与进程启动命令保持稳定。各服务共用 PostgreSQL，数据库映射和迁移仍需统一维护。

## 验证

- [仓库边界检查](../../../../.github/workflows/scripts/check_repository.py)检查服务对 HTTP 层和其他服务仓储的依赖。[反例测试](../../../../test/unit/test_repository_guards.py)覆盖相对导入与动态导入。
- [账号测试](../../../../test/integration/identity/test_accounts.py)验证注册、登录与账号停用。[项目测试](../../../../test/integration/workspace/test_chat_projects.py)和[文件测试](../../../../test/integration/workspace/test_chat_files.py)验证用户归属和附件副本。
- 按[开发指南](../../development.md#后端测试分层)运行离线测试和按需启用的服务集成测试。
