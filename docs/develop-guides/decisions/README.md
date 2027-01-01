# 工程决策记录

决策记录保存非平凡工程变更的背景、决定、真实替代方案、后果与验证入口。它补充代码与 `ARCHITECTURE.md`，不替代源码或测试作为运行时事实来源。

当前 Agent 能力与运行边界见 [Agent 扩展与跨会话协作](implemented/2026-12-15-agent-extensions.md)。 执行段接续、等待点与结果归属见 [Turn 统一管理执行段与结果](implemented/2026-12-21-turn-lifecycle.md)。会话、轮次、输入与命令边界见[轮次与输入回执](implemented/2026-12-22-turn-resources.md)。创建子会话、委派输入和恢复方式见[协作会话与检查点恢复](implemented/2026-12-22-cooperation-sessions.md)。路由和客户端迁移见 [Agent 会话 API](implemented/2026-12-22-agent-session-api.md)。

[原始输入与会话消息](implemented/2026-12-29-agent-input.md)记录接收、消费与正式消息的事务边界。

工具声明、审批恢复、执行结果和旧表迁移见[工具执行由当前 Run 的审计消息记录](implemented/2026-12-31-tool-execution.md)。

[视觉 MCP 和地球观测工具](implemented/2026-12-29-vision-mcp.md)记录独立部署、图片发送审批和产物交付边界。

[Agent 执行评测](implemented/2026-12-29-agent-execution-eval.md)记录 RGB 题目的执行判定、失败证据与重跑边界。

知识库当前行为见[发布与读取边界](implemented/2026-12-14-knowledge-publication.md)、[检索、引用与图谱证据](implemented/2026-12-21-knowledge-retrieval.md)和[个人知识库与共享管理目录](implemented/2026-12-27-knowledge-management.md)。评估任务与报告见[知识库评估基准与运行记录](implemented/2026-12-27-knowledge-evaluation.md)。其余提案见[导入、图谱恢复与检索增强](proposed/2026-12-21-knowledge-graph.md)。

回答评价的归属和管理员可见范围见[本人回答反馈](implemented/2026-12-27-answer-feedback.md)。

聊天资源的访问范围与证据关联见[聊天资源提及、文件副本与回答引用](implemented/2026-12-23-chat-resources.md)。

会话提及后的读取、历史搜索与结果展示见[主智能体查询历史消息](implemented/2026-12-27-thread-messages.md)。

个人密钥和诊断使用的[完整路由模板](implemented/2026-12-30-fastapi-route-templates.md)随 FastAPI 升级核对。

HTTP 路由与服务之间的模型归属见[按使用范围组织 API 模型](implemented/2026-12-23-api-schemas.md)。

工具注册信息、配置说明和参数的可见范围见[内置工具目录](implemented/2026-12-27-tool-catalog.md)。执行命令与写入文件的确认时机见[会话工具调用审批](implemented/2026-12-27-tool-approval.md)。全站服务选择、密钥和调用边界见[网页搜索与正文抓取](implemented/2026-12-27-web-search.md)。图片生成、编辑和本地 OCR 见[图片外发审批与媒体工具的执行归属](implemented/2026-12-27-media-approval.md)。

用户和表的授权、查询限制与结果保留见[会话中的 MySQL 只读报表工具](implemented/2026-12-27-mysql-tools.md)。
图片模型的选用、文件归属和预览权限见[会话图片的生成、编辑和交付](implemented/2026-12-27-image-tools.md)。

会话文件的读取权限和解析产物见[会话文件的本地 OCR 与解析结果](implemented/2026-12-27-ocr-parse-file.md)。

成员间通信、用户接管和整树控制见[协作会话的访问、通信与停止](implemented/2026-12-23-session-cooperation.md)。

取消收尾、任务补投和定时触发恢复见[Agent 取消、故障收尾与重启恢复](implemented/2026-12-24-run-recovery.md)。

个人空间的搜索范围、目录上传与删除保护见[个人工作区的文件管理和搜索](implemented/2026-12-27-workspace-files.md)。

项目目录、容器挂载和旧库兼容见[项目工作目录与运行容器](implemented/2026-12-26-project-workdir.md)。

个人命令时限、空闲休眠与实例管理见[个人沙箱偏好与环境管理](implemented/2026-12-27-user-sandbox.md)。

智能体、模型、技能和 MCP 的配置入口见[智能体管理页](implemented/2026-12-26-agent-management.md)。角色创建权限与复制范围见[管理员新建与复制全局智能体](implemented/2026-12-27-agent-lifecycle.md)。 默认角色与旧库清理范围见[内置角色保留通用对话和资料检索](implemented/2026-12-30-agent-presets.md)。

按服务浏览工具和角色归属见 [MCP 服务目录与工具发现](implemented/2026-12-27-mcp-catalog.md)。知识库的授权与传输分别见[单库只读 MCP 接入](implemented/2026-12-27-knowledge-mcp.md)和[FastMCP 服务端](implemented/2026-12-30-knowledge-fastmcp.md)。个人端点登记、连接测试与授权见[个人 MCP 服务、凭据和运行身份](implemented/2026-12-27-personal-mcp.md)。跨部门的权限变更见[受管库的 MCP 文档读取权限](implemented/2026-12-27-knowledge-mcp-grants.md)。

技能发版、文件比较和恢复见[Skill 历史版本与恢复](implemented/2026-12-27-skill-versions.md)。

账户资料、个人消息活动和令牌失效规则见[账户资料与本人改密](implemented/2026-12-27-account-security.md)。

个人集成的授权范围和撤销方式见[个人 API 密钥与只读调用](implemented/2026-12-27-personal-api-keys.md)。

应用的等待点范围与恢复方式见[应用输入的人工回答与工具审批](implemented/2026-12-27-app-answers.md)。
跨项目偏好的读写、关闭与清空见[主会话的个人长期记忆](implemented/2026-12-27-user-memory.md)。

全站聚合统计的权限和时间范围见[管理员数据总览](implemented/2026-12-27-admin-dashboard.md)。

定时任务的配置、手动运行及历史归属见[定时任务管理](implemented/2026-12-27-schedule-management.md)。

个人任务的跨库查询、计数与操作见[个人任务中心](implemented/2026-12-27-job-center.md)。

聊天页的计量范围、时序与失败提示见[消息详情与用量](implemented/2026-12-27-message-inspector.md)。

账号查询范围、管理员保护与停用后的访问行为见[管理员查看与启停用户](implemented/2026-12-27-user-admin.md)。

外部服务的授权、密钥轮换和会话归属见[应用密钥与终端用户的隔离](implemented/2026-12-27-api-apps.md)。

成员归属和知识权限的生效条件见[部门目录、成员归属与知识库授权](implemented/2026-12-27-departments.md)。

空库初始化与存量库升级见[PostgreSQL 业务库基线](implemented/2026-12-29-database-baseline.md)。旧链的[身份表初始化](archived/2026-12-27-identity-bootstrap.md)和[并行迁移汇合](archived/2026-12-27-parity-migrations.md)已归档。

首页路由与一次性输入交接见 [AM 首页与新对话草稿](implemented/2026-12-27-home.md)。

工作区技能安装、用户确认和改进记录见[对话内的技能审核与改进线索](implemented/2026-12-27-skill-tools.md)。

技能编辑的离开确认与登录回跳见[技能编辑的站内导航确认](implemented/2026-12-27-skill-navigation.md)。

管理员请求日志、运行参数和调试范围见[系统诊断与对话调试](implemented/2026-12-27-diagnostics.md)。

不同凭据的用途、账号统计口径和迁移依赖见[个人设置与工具授权的组合部署](implemented/2026-12-27-capabilities.md)。

业务服务的职责划分、进程入口和跨服务调用见[后端业务服务边界](implemented/2026-12-27-backend-services.md)。

测试账号、数据隔离与 CI 通过条件见[系统测试的隔离与结果判定](implemented/2026-12-30-isolated-system-tests.md)。

## 生命周期目录

按需在 `docs/develop-guides/decisions/` 下创建对应子目录（仅在存在记录时创建空目录以外的文件）：

- `proposed/`：尚未实施的提案，用于较大或跨模块改动前对齐方向与验收场景。
- `implemented/`：已合入生效的当前决定，使用现在时表述。
- `rejected/`：明确放弃且值得保留原因的提案，不构成实现约束。
- `archived/`：已冻结或被后续决定完全取代的历史记录。

提案实施稳定后，将文件移入 `implemented/` 并改写为现在时，删除提案阶段的进度列表与“应当”式描述；若影响系统边界或长期不变量，将精炼结论同步至根 [ARCHITECTURE.md](../../../ARCHITECTURE.md)。被部分取代时交叉链接；完全失去当前价值时移入 `archived/`。

`docs/vibe/` 已加入 `.gitignore`，仅用于本地临时计划与草稿，不进入 Git 也不作为决策或历史依据。

## 何时需要

满足任一条件时编写决策记录：

- 改变持久状态模型、事务发布点、Run/Worker 生命周期或权限隔离边界；
- 改变跨模块或对外公开契约；
- 引入新的核心抽象、基础设施依赖或需要长期维护的取舍。

普通 bug 修复、单点调整、局部文案或机械重构直接实施，无需创建决策文档。

## 文件命名与模板

文件名使用 `YYYY-MM-DD-topic.md`。

### `proposed` 模板

```markdown
# 决策标题

状态：proposed
类型：feature | architecture | simplification | bug-fix
Owner：相关代码或文档边界

## 问题与目标
## 方案与取舍
## 替代方案
## 核心验收场景
```

### `implemented` 模板

```markdown
# 决策标题

状态：implemented
类型：feature | architecture | simplification | bug-fix
Owner：相关代码或文档边界

## 问题
## 决策
## 替代方案
## 后果
## 验证
```

记录应保持精炼（建议 30~80 行），聚焦边界、取舍与验收重点，不保存逐函数清单、施工流水账或推断过程。
