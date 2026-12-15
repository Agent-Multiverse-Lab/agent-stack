# Skill 安装、授权与 Agent 读取

状态：implemented
类型：architecture
Owner：Skill Service、Agent Worker、Sandbox Service

## 问题

个人 Skill 只对本人开放。共享 Skill 可以限定可读用户。一个包可以供多个主、子 Agent 使用。
Agent 的文件工具和命令沙箱需要看到相同的文件。只过滤提示词仍会允许工具直接读取未授权的包。
同一会话会复用 checkpoint，停用技能后还需要更新模型收到的目录。

## 决策

- PostgreSQL 中的 `skill` 记录拥有正文与资产。正文保留完整的 `SKILL.md`，附件按包内路径存储 Base64 数据。
  `version` 来自包声明，`content_hash` 覆盖有序路径与文件内容。独立的 `revision` 在每次写入时更换，包括仅修改授权或启停的请求。
- `skill_agent` 关联多位 Agent。删除 Agent 通过外键级联解除关联，保留技能本身。没有关联的包仅供管理。
  私有包通过 `uid` 判定归属，共享包由管理员管理。共享授权省略名单时允许全部登录用户，显式空名单不授予读取权限。
  管理权限允许查看被停用的共享包。运行时始终检查启用状态、用户读取权限与 Agent 关联。
- 草稿与上传者绑定，有效期一小时。确认时锁住草稿，在同一事务写入技能、关联并消费草稿。新上传顺带清理过期草稿。
  安装沿用全局唯一 slug，冲突返回 409。持有旧修订的编辑、授权、停用和删除请求也返回 409。
- 普通、子 Agent 及恢复 Run 在构图前按用户与 Agent 重建只读目录。PostgreSQL 事务锁让同一视图的刷新排队，
  共享行锁覆盖读取与发布。未变的包复用目录，仅为变化的授权包加载正文与资产。文件锁协调跨进程发布与撤下。
- 挂载根目录保持稳定。每个包先写入挂载外的同文件系统临时目录，再按目录移入。
  撤权、停用、解除绑定或删除时，持写锁在提交前撤下失效副本。旧事务清理结束后才允许同名安装。
  授权仍有效的内容修改在下一次刷新可见。已经打开的文件、读过的工具结果及对话历史无法追溯撤回。
- 主、子 Agent 文件工具和命令后端均使用只读 `/skill`。每次模型请求从当前视图解析清单，避免恢复旧 checkpoint 时继续使用过期元数据。
  用户显式引用 `@skill:<slug>` 只表达使用意图，服务端依然决定可见内容。
- Docker 继续按 Run 复用。Cube 挂载在 VM 创建时确定，使用投影的 VM 以用户和 Agent 视图区分，同一角色的多个 Run 可复用。
  工作区仍由同一用户共享。参见[工作区与命令执行](2026-12-08-sandbox-service-separation.md)。

## 替代方案

唯一的 `bound_agent_id` 适合随 Agent 删除的专属技能。复用同一包需要多对多关联。
只保存 `dir_path` 能减轻数据库体积，同时要处理目录版本、跨进程发布和孤立内容回收。
当前上传限制适合由数据库在同一事务内保存小包，磁盘目录仅用作可重建的副本。

## 后果

API 与 Worker 需要共享可写的 `skill-views`，只读的内置源 `skills` 继续由部署者维护。多角色会增加 Cube VM 数量和磁盘用量。
共享技能收回权限时会检查现有用户视图。若撤下后数据库提交失败，下一次刷新依据已提交状态重建副本。
目录替换期间并发读取可能短暂找不到对应包。用户自己的工作区和历史消息仍保留已复制的内容。

## 验证

- [包解析与摘要](../../../../test/unit/test_skill_package.py)
- [导入、权限、文件、投影与子 Agent 多轮调用](../../../../test/integration/test_skills.py)
- [PostgreSQL 迁移与并发写入](../../../../test/integration/services/test_skill_postgres.py)
- [Cube 复用与挂载](../../../../test/integration/test_sandbox_provider_service.py)
- [安装与编辑交互](../../../../frontend/src/layouts/MainLayout/components/settings-extensions/Skill.test.tsx)
