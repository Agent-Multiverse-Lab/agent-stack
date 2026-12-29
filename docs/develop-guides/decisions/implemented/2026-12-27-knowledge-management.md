# 个人知识库与共享管理目录

状态：implemented

类型：feature

Owner：Knowledge、Web

## 问题

本人创建的受管库同时出现在本人库列表与管理目录中。两个列表直接求差会隐藏受管库，
以创建者或登录账号的系统角色判断管理权也会误判。外部连接器还存在能查询但不能导入文件的情况。

## 决策

[本人库响应](../../../../backend/api/router/knowledge/bases.py)增加布尔字段 `is_managed`，
从已有设置提取，保留原来的可见集合和配置白名单。
[知识库页](../../../../frontend/src/pages/knowledge/KnowledgePage.tsx)把本人非受管库放在个人视图，
共享与管理视图按 ID 排除这些库。两个视图不共用个人详情链接。

[目录请求](../../../../frontend/src/api/knowledge-catalog.ts)通过管理列表确认知识域身份，
仅在收到 403 时请求成员摘要。管理列表成功后可查阅可见库，写入还要求该库的 `can_manage`。
服务端逐次校验[工作台权限](../../../../backend/services/knowledge_service/access.py)和[导入规则](../../../../backend/services/knowledge_service/imports.py)。

## 替代方案

收窄本人库列表会影响会话和引用等现有调用者。引入新的聚合查询接口则需要重复处理来源授权、
分页与故障隔离。页面复用每库查询接口，保留分库结果和错误，不对不同来源的分数做统一排名。

## 后果

成员仅浏览摘要。知识库管理员从类型接口获取可新建的来源与连接字段，更新时省略未修改的共享和连接配置。
外部库仅参与内容查询，飞书可按节点阅读。文件名查询和导入限定在支持文档的库。
导入先绑定库暂存，再按暂存标识登记，重试沿用同一清单。页面不保存凭证、角色或暂存标识到本地存储。

## 验证

后端见[目录契约测试](../../../../test/integration/identity/test_departments.py)。
前端见[目录权限](../../../../frontend/src/pages/knowledge/components/KnowledgeCatalog.test.tsx)、
[跨库检索](../../../../frontend/src/pages/knowledge/components/CatalogSearchDialog.test.tsx)和
[导入回执](../../../../frontend/src/api/knowledge-import.test.ts)。
