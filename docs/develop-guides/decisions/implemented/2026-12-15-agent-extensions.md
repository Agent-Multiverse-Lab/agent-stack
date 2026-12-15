# Agent 扩展与跨会话协作

状态：implemented
类型：architecture
Owner：Agent、Extensions、Agent Worker

## 问题

检索 Agent 接到任务后也可能需要其他 Agent 核对证据。只给入口 Agent 挂载委派中间件会限制协作方向。
一次委派可能需要人工回答、执行多次 Run。按首个 Run 等待结果，会把中断误判成任务结束。
所有 Worker 如果都持有租约等待其他任务，队列中的任务就无法执行。

## 决策

[Agent](../../../../backend/agents/) 管理会话、请求、Turn、Run、协作权限和执行图。
[扩展](../../../../backend/extensions/) 下的工具、Skill 与 MCP 分别维护服务和仓储。工具读取进程内注册信息，MCP 读取服务配置，Skill 使用数据库。
Agent 详情接口与执行图共用内置工具定义。两类执行图都装配[同一组协作工具](../../../../backend/extensions/tools/builtin/collaboration.py)。工具从运行上下文获取调用方，模型不能填写用户、调用方会话或 Run。

| 操作 | 约束 |
| --- | --- |
| `list_agents` | 返回启用的 Agent。仅供内部调用的配置仍可参与协作 |
| `spawn_agent` | 创建独立 Session、thread_id、会话关系及首轮任务 |
| `send_task` | 向本会话直接创建的空闲会话追加新 Turn，沿用会话模型和检查点 |
| `get_turn`、`cancel_turn` | 校验用户、直接会话关系及该轮委派来源。取消只沿本次委派链传播 |
| `wait_for_turns` | 支持等待任一或全部轮次终结。人工中断仍属于未完成轮次 |

请求实际派发时，Turn 服务在同一事务创建 Turn 和首个 Run。人工恢复沿用 Turn 并创建新的 Run。
同一会话最多保留一个开放 Turn。会话关系记录分化，Run 的 `created_by_run_id` 记录本次委派或人工恢复的来源。
工具重放由调用方轮次和工具调用标识去重。事务提交后才投递任务。

等待未满足时，LangGraph 保存中断点。Worker 把等待条件写入当前 Run，结束本次 execution 并释放租约，Run 保留会话执行位置。
任务结束或挂起事务提交后都会检查等待条件。满足条件时，Worker 用新的 execution 领取原 Run 并恢复检查点。巡检补投遗漏的唤醒。

LangGraph 恢复后会重置事件序号，并重放等待工具的开始事件。检查点同时记录中断 ID 和工具调用 ID。
前者定位要恢复的中断，后者让仍在运行且参数一致的等待调用复用原审计记录。审计保留首次开始时间和序号，
清除挂起时的临时错误，以真正返回结果的时间标记结束。跨执行缺少连续的单调时钟，耗时留空。

Worker 启动和周期巡检共用过期检查。新进程上线时保留其他进程持有的有效租约，锁定 Run 后复查执行归属与到期时间。失联执行须等租约失效后再收敛。该等待窗口允许多个 Worker 并行和滚动重启。

人工提问先随消息提交，再由 Worker 根据最终状态写入 Redis Stream。中断发布一次提问和一次结束事件，取消优先时只发布取消终态。正常完成和失败也由同一处发布一次结束事件，保留原始 chunk。事件缺失仍可从数据库恢复。

每个 Agent Worker 的并发执行共用一条独立的取消订阅。按 Run ID 路由，每次执行独立注销。注册、收到消息和订阅确认后查询数据库，并每两秒批量补查一次，覆盖发布失败。连接或查询失败时重试，只有数据库确认取消才通知执行器。普通 Redis 命令使用有界阻塞连接池，高峰时可等待一个流读取周期加五秒。

## 替代方案

每种执行图单独定义委派工具需要重复维护授权逻辑。轮询持有 Worker 会限制并发。单独引入调度系统需要额外维护投递和恢复状态。

## 后果

已有库需升级至 `0043_peer_agents`。旧角色列仅为回退保留。`internal_only` 控制用户能否直接发起会话，`run_type=subagent` 记录委派来源。
调用方结束时会收回该轮仍在执行的委派。需要结果的 Agent 应先等待。向忙碌会话追加任务会被拒绝。

## 验证

[协作集成测试](../../../../test/integration/services/test_agent_collaboration.py) 覆盖 PostgreSQL 并发、检查点、跨会话访问、递归取消及恢复后的最终输出。单并发用例在独立 Redis 中运行一个 ARQ Worker，固定模型输出，核对委派执行顺序及原 Run 的两次 execution。
[消息审计测试](../../../../test/integration/test_message_audit.py) 验证等待调用重放、参数冲突和终态保护。
[请求派发测试](../../../../test/integration/services/test_agent_run_request_dispatch.py) 覆盖迁移和事务边界。[租约测试](../../../../test/integration/test_agent_run_lease.py) 覆盖超时与回收。
