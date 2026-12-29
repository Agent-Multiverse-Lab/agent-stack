# 部门目录、成员归属与知识库授权

状态：implemented

类型：feature

Owner：身份管理、知识库、Web 设置

## 问题

知识身份和共享范围里的部门编号缺少可核验的目录。直接分配或复用编号可能使成员获得旧授权。
部门管理员离任、账号停用和部门停用也需要分别生效。

## 决策

[部门管理](../../../../frontend/src/layouts/MainLayout/components/SettingsDepartments.tsx)沿用站点管理员入口。
[管理接口](../../../../backend/api/router/identity/departments.py)在 `/api/admin/departments` 下复核站点权限。
首位管理员可以使用已启用且未分配的现有账号，或随部门在同一事务中创建邮箱账号。
新账号沿用邮箱登录、系统生成 UID 和密码哈希，不能借创建部门注册站点管理员邮箱。

[成员归属](../../../../backend/services/identity_service/departments.py)使用 `knowledge_identity.department_id` 外键。
每个账号同时属于至多一个部门。调动时先移出再加入，移出即撤销原部门授予的管理员身份。
部门管理员在部门启用时具有知识域 `admin` 角色，按已有知识库权限规则管理本人创建或获得授权的库。
管理站点账号和调整成员归属仍需站点管理员权限。独立的 `admin`、`superadmin` 角色保留。

[有效身份查询](../../../../backend/services/knowledge_service/repositories/knowledge_repository.py)用于工作台、个人受管库、任务和 Agent 工具。
停用部门会暂停部门匹配和部门授予的角色，启用时按现存关系恢复。停用账号继续由[账号鉴权](2026-12-27-user-admin.md)拒绝。
知识管理员通过 `GET /api/knowledge/departments` 仅获取可选的部门名称与编号。
[共享写入](../../../../backend/services/knowledge_service/access.py)验证读取和管理范围，锁定启用的部门行直至事务提交。
删除部门先锁定部门再检查成员及两种共享范围。默认部门、仍有成员或仍被知识库引用的部门均不可删除。

## 替代方案

直接改写知识角色会在撤销部门授权时丢失独立授权。复制一份部门成员表则会使工作台和现有工具读取不同的归属。
单独保存部门授予的管理员标记，让两种角色有各自的撤销边界。

## 后果

[迁移 0071](../../../../migrate/versions/0071_departments.py)保留既有编号，为已有成员的部门生成可编辑名称。
仅被共享范围引用的编号先置为停用，避免新部门继承旧权限。升级前需处理越界的存量编号。
新库创建默认部门，不自动分配账号。降级会丢失部门名称、描述和创建时间，保留成员编号及原有共享配置。
存在停用部门或部门管理员授权时，迁移拒绝降级。管理员需先备份并核对访问影响。

## 验证

[HTTP 与 SQLite 测试](../../../../test/integration/identity/test_departments.py)覆盖角色分离、原子创建、成员调动、启停和引用冲突。
[管理面板测试](../../../../frontend/src/layouts/MainLayout/components/SettingsDepartments.test.tsx)和
[范围选择测试](../../../../frontend/src/pages/knowledge/components/DepartmentChoices.test.tsx)检查确认、错误提示和提交的授权编号。
