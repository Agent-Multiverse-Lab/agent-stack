# 管理员查看与启停用户

状态：implemented
类型：feature
Owner：身份路由与设置面板

## 问题

管理员需要在保留成员数据的前提下暂停和恢复访问。个人账户页只展示当前用户，跨账号查询与写入需要独立的权限边界。

## 决策

- [用户管理路由](../../../../backend/api/router/identity/user_admin.py)的查询和写入都依赖 [AdminUser](../../../../backend/api/dependencies/auth.py)。登录身份由服务端确定，管理员身份沿用 `ADMIN_EMAILS`。
- [用户仓储](../../../../backend/services/identity_service/repository.py)先按邮箱或 UID 字面子串和启用状态筛选，再按主键倒序分页。管理查询只读取身份与状态字段，响应使用独立白名单，角色由服务端计算。
- 写入显式指定目标启用状态。服务端拒绝修改本人，在同一事务中锁定并读取目标账号，拒绝修改任何管理员，只允许变更普通成员的 `is_active`。重复提交相同状态保持原结果。
- [设置面板](../../../../frontend/src/layouts/MainLayout/components/SettingsUsers.tsx)仅在管理员打开用户管理时查询，展示完整 UID、邮箱、角色和状态。启停前确认目标与影响，成功后重新读取当前筛选结果。

## 替代方案

直接删除账号会引入历史数据归属和恢复问题。把角色改为可编辑字段会产生第二套授权来源。沿用现有用户表和部署配置可保持访问控制与其他管理接口一致。

## 后果

停用后，[登录](../../../../backend/api/router/identity/auth.py)拒绝签发新令牌，已持有令牌的用户在下一次请求鉴权时被拒绝。已开始的请求和后台任务继续执行。
停用保留数据和令牌本身，重新启用后仍在有效期内的令牌可以再次通过鉴权。永久撤销令牌需要独立的会话失效机制。

## 验证

- [后端测试](../../../../test/integration/identity/test_user_admin.py)用内存数据库验证权限、字段白名单、筛选分页、幂等写入、登录和已有令牌的行为。
- [面板测试](../../../../frontend/src/layouts/MainLayout/components/SettingsUsers.test.tsx)验证入口隔离、确认与取消、失败保留状态和搜索时忽略过期响应。
