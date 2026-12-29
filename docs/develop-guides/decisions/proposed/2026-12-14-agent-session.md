# 统一 Agent 会话的名称与持久化标识

| 状态 | 类型 | 涉及模块 |
| --- | --- | --- |
| proposed | simplification | 数据库、会话服务、Run、审计、Web |

当前实现及 0043 之后的会话关系表见 [Agent 扩展与跨会话协作](../implemented/2026-12-15-agent-extensions.md)。

## 问题与目标

同一份会话数据同时被项目列表、消息、任务派发、子任务、审计和沙箱使用。把持久化实体统一命名为 `AgentSession`，保留已有会话、消息归属和检查点。

## 方案与取舍

- 通过 Alembic 原地将 `conversation` 改名为 `agent_session`，将消息和 Run 的外键列统一为 `agent_session_id`。会话关系使用 `subagent_session_relation`。保留主键值、关联方向和软删除标记。
- `agent_session.id` 是数据库内部主键。`thread_id` 是对外的稳定标识，也是 LangGraph 查找检查点的依据。保留现有 Thread 接口、URL、历史书签和访问控制。
- 用 `AgentSessionRepository` 读写会话。数据库事务继续使用 SQLAlchemy 的 `Session`。会话改名不改变任务的派发、等待或取消规则。
- 会话列表接受升级前签发的分页游标。已上传的对象继续按保存的键读取。
- Langfuse 沿用原有的 `langfuse_session_id`。原先记录字符串 Thread 标识的自定义字段改为 `thread_id`，按旧字段筛选的面板需更新。

## 替代方案

复制会话到新表需要重建引用并处理双写。只改 Python 类名又会留下两套命名。原地改名让已有引用继续有效，代价是升级时需协调应用版本和数据库结构。

## 发布与回滚

暂停旧 API、Worker 和沙箱服务写入，备份数据库。已有 0038 库先执行 `alembic upgrade head`，再启动新版本。旧表尚在时阻止启动自动建出空的新表。回滚时先停止新服务，执行 `alembic downgrade 0038_model_provider_api_key_env`，再切回旧版本。

## 核心验收场景

- 在带消息、Run 和委派关系的数据库升级、回滚，验证标识、关联、序列与约束。
- 创建会话、读取历史、恢复中断、查询项目、取消任务时使用相同的会话归属。其他用户无法通过已知的 Thread 读取数据。

## 验证入口

- [升级与回滚脚本](../../../../migrate/versions/0039_agent_session.py)和[数据库约束测试](../../../../test/integration/services/test_agent_run_execution_schema.py)
- [旧分页游标和项目隔离](../../../../test/integration/workspace/test_chat_projects.py)、[消息与历史查询](../../../../test/integration/agent/test_thread_agent_session_service.py)和[请求派发](../../../../test/integration/services/test_agent_run_request_dispatch.py)
