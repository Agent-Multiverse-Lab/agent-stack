# 协作会话与检查点恢复

状态：implemented
类型：architecture
Owner：Agent 服务、Worker 与聊天页

## 问题

一个委派可能先排队，再经过多次执行和人工提问。只保存首次执行的标识，无法区分尚未派发的输入、正在等待的轮次与已经完成的结果。等待方占用 Worker 还会阻塞单并发队列。

## 决策

- [协作会话](../../../../backend/services/agent_service/collaboration/sessions.py)将名称、根线程、路径、项目和配置快照保存在会话上。名称允许 1 到 64 个英文字母、数字、下划线或连字符，子会话默认最多两层，可用 `MAX_COOPERATION_DEPTH` 调整。协作分支创建时沿用根会话的项目和目录，归属固定。
- `create_session` 默认继承当前角色的配置和模型。指定角色时使用目标角色配置。独立根会话需要可公开运行的角色，保留项目归属，使用独立的会话树。会话访问范围与整树控制见[协作会话的访问、通信与停止](2026-12-23-session-cooperation.md)。
- [委派服务](../../../../backend/services/agent_service/collaboration/dispatch.py)使用调用方轮次与工具调用标识去重。首条任务与追加输入共用队列。用 `submit_input` 按线程标识、直属名称或本树完整路径追加任务，排队期间用 `input_id` 追踪。派发后才分配 Turn。相同调用标识携带不同意图会被拒绝。
- `wait_inputs` 默认等待 300 秒，允许 1 至 86400 秒。挂起时保存中断标识、输入或轮次、截止时间并释放租约。[恢复服务](../../../../backend/services/agent_service/collaboration/recovery.py)在会话、Run、Turn 行锁内复查等待点并创建同轮后继。超时只返回进度。并行等待只回答就绪或到期的组。定期扫描覆盖丢失的通知和未认领的后继。
- 用户通过 `GET /api/v1/agents/sessions/{session_id}/cooperation` 获取整棵有效会话树与待回答问题。[聊天页](../../../../frontend/src/pages/chat/components/CooperationQuestions.tsx)按目标会话的当前 Turn、Run 和等待点提交回答，保留当前聊天的事件订阅。重复回答共用请求标识，过期回答不会写入新执行。

## 替代方案

只按 Run 轮询结果无法表示排队输入。重新领取同一个 Run 能沿用旧协议，但中断前后的审计难以区分。保留旧工具名称和旧版挂起记录的处理逻辑，新委派使用持久输入和独立恢复段。

## 后果

在启用新 API 和 Worker 前执行 `alembic upgrade head`。[0048 迁移](../../../../migrate/versions/0048_cooperation_sessions.py)按有效父子关系回填项目和路径，历史分支名采用 `child-<id>`。历史会话没有原配置快照时沿用现有角色配置。降级会删除新增的会话快照和命名字段。切换版本前应先处理仍在等待的新轮次。

## 验证

- [会话与模型测试](../../../../test/integration/agent/test_collaboration_model_binding.py)覆盖项目继承、排队、重放、超时和取消。[迁移测试](../../../../test/integration/agent/test_cooperation_session_migration.py)检查嵌套分支和回退。
- [真实队列测试](../../../../test/integration/services/test_agent_collaboration.py)在隔离的 PostgreSQL 和 Redis 上检查行锁、并发唤醒、工具检查点和单槽 Worker。
- [轮次 HTTP 测试](../../../../test/integration/agent/test_turn_resources.py)验证会话授权和过期等待点。[聊天页测试](../../../../frontend/src/pages/chat/ChatPage.timer.test.tsx)检查回答其他会话提问期间的当前会话订阅。
