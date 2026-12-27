# 工程决策记录

决策记录保存非平凡工程变更的背景、决定、真实替代方案、后果与验证入口。它补充代码与 `ARCHITECTURE.md`，不替代源码或测试作为运行时事实来源。

当前 Agent 能力与运行边界见 [Agent 扩展与跨会话协作](implemented/2026-12-15-agent-extensions.md)。 执行段接续、等待点与结果归属见 [Turn 统一管理执行段与结果](implemented/2026-12-21-turn-lifecycle.md)。会话、轮次、输入与命令边界见[轮次与输入回执](implemented/2026-12-22-turn-resources.md)。创建子会话、委派输入和恢复方式见[协作会话与检查点恢复](implemented/2026-12-22-cooperation-sessions.md)。路由和客户端迁移见 [Agent 会话 API](implemented/2026-12-22-agent-session-api.md)。

知识库当前行为见[发布与读取边界](implemented/2026-12-14-knowledge-publication.md)、[检索、引用与图谱证据](implemented/2026-12-21-knowledge-retrieval.md)、[工作台的导入、发布和共享](implemented/2026-12-21-knowledge-workbench.md)和[个人知识库与共享管理目录](implemented/2026-12-27-knowledge-management.md)。评估任务与报告见[知识库评估基准与运行记录](implemented/2026-12-27-knowledge-evaluation.md)。其余提案见[导入、图谱恢复与检索增强](proposed/2026-12-21-knowledge-graph.md)。

回答评价的归属和管理员可见范围见[本人回答反馈](implemented/2026-12-27-answer-feedback.md)。

聊天资源的访问范围与证据关联见[聊天资源提及、文件副本与回答引用](implemented/2026-12-23-chat-resources.md)。

HTTP 路由与服务之间的模型归属见[按使用范围组织 API 模型](implemented/2026-12-23-api-schemas.md)。

工具注册信息、配置说明和参数的可见范围见[内置工具目录](implemented/2026-12-27-tool-catalog.md)。

用户和表的授权、查询限制与结果保留见[会话中的 MySQL 只读报表工具](implemented/2026-12-27-mysql-tools.md)。

成员间通信、用户接管和整树控制见[协作会话的访问、通信与停止](implemented/2026-12-23-session-cooperation.md)。

取消收尾、任务补投和定时触发恢复见[Agent 取消、故障收尾与重启恢复](implemented/2026-12-24-run-recovery.md)。

个人空间的搜索范围、目录上传与删除保护见[个人工作区的文件管理和搜索](implemented/2026-12-27-workspace-files.md)。

项目目录、容器挂载和旧库兼容见[项目工作目录与运行容器](implemented/2026-12-26-project-workdir.md)。

智能体、模型、技能和 MCP 的配置入口见[智能体管理页](implemented/2026-12-26-agent-management.md)。角色创建权限与复制范围见[管理员新建与复制全局智能体](implemented/2026-12-27-agent-lifecycle.md)。

按服务浏览工具和角色归属见 [MCP 服务目录与工具发现](implemented/2026-12-27-mcp-catalog.md)。

技能发版、文件比较和恢复见[Skill 历史版本与恢复](implemented/2026-12-27-skill-versions.md)。

账户资料、个人消息活动和令牌失效规则见[账户资料与本人改密](implemented/2026-12-27-account-security.md)。

全站聚合统计的权限和时间范围见[管理员数据总览](implemented/2026-12-27-admin-dashboard.md)。

定时任务的配置、手动运行及历史归属见[定时任务管理](implemented/2026-12-27-schedule-management.md)。

个人任务的跨库查询、计数与操作见[个人任务中心](implemented/2026-12-27-job-center.md)。

聊天页的计量范围、时序与失败提示见[消息详情与用量](implemented/2026-12-27-message-inspector.md)。

账号查询范围、管理员保护与停用后的访问行为见[管理员查看与启停用户](implemented/2026-12-27-user-admin.md)。

技能版本、定时任务和回答反馈同时上线的升级路径见[并行功能的迁移汇合](implemented/2026-12-27-parity-migrations.md)。

首页路由与一次性输入交接见 [AM 首页与新对话草稿](implemented/2026-12-27-home.md)。

技能编辑的离开确认与登录回跳见[技能编辑的站内导航确认](implemented/2026-12-27-skill-navigation.md)。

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
