# Skill 历史版本与恢复

状态：implemented
类型：feature
Owner：Skill Service、智能体管理页

## 问题

技能的正文和附件一起构成可运行的包。修改后，管理者需要比较文件并恢复原来的包，同时保留之后的撤权、停用和 Agent 调整。
`SKILL.md` 声明的版本号可以重复，当前写入修订也会随授权操作变化。两者都无法标识一份独立保留的历史包。

## 决策

- [版本接口](../../../../backend/api/router/extensions/skills.py)沿用[安装与授权](2026-12-14-agent-skills.md)的管理边界。
  个人包归所有者管理，共享包归管理员管理。历史可能含有已移除的敏感内容，普通读者只访问当前包。内置包和安装草稿没有历史入口。
- 手动发版在 PostgreSQL 中按安装 ID 保存完整正文、Base64 附件、摘要、时间和独立版本号。列表只读摘要字段。
  历史不参与 Agent 发现、运行投影或普通导出。删除安装时级联删除快照，同名重装从空历史开始。
- 发版、恢复和删除快照都持有当前安装的写锁并检查编辑器修订。发版与删除只改变历史。
  列表和比较持共享锁，比较也检查当前修订。界面遇到外部修改要求显式重载，未保存修改时禁用发版与恢复。
- 恢复前重新执行[包校验](../../../../backend/services/extension_service/skills/package.py)，核对名称与完整文件树摘要。
  事务只替换当前包及派生信息，更新修订与修改者。当前启停、授权和 Agent 关联保持原值。下次 Run 按新修订刷新投影。
- 比较从历史版本指向当前已保存内容或另一历史版本。返回变化的路径和增删改类型，二进制文件只显示状态。
  [差异预览](../../../../backend/services/extension_service/skills/versions.py)限制输入体积、行数、计算量与输出体积，超限仍列出路径。

## 替代方案

按次保存自动归档会把临时编辑和权限修改也带入历史。显式发版让管理者决定保留哪些内容。
磁盘快照需要跨进程处理引用回收和提交失败补偿。沿用现有数据库包格式可以将内容和快照放在同一事务边界内。

## 后果

每个安装最多保留 50 份不同内容的快照，重复内容返回冲突。达到上限后由管理者选择删除旧版本。
恢复会覆盖未发版的已保存内容。需要保留时先发版。数据库备份包含历史文件，按技能正文的隐私要求管理。
[迁移](../../../../migrate/versions/0058_skill_versions.py)保留现有安装，存在快照时拒绝降级。

## 验证

- [权限、完整性与事务回滚](../../../../test/integration/extension/test_skill_versions.py)和[差异边界](../../../../test/unit/extension/test_skill_versions.py)
- [PostgreSQL 并发与迁移](../../../../test/integration/services/test_skill_postgres.py)
- [版本面板交互](../../../../frontend/src/pages/agent/components/extensions/SkillHistory.test.tsx)
