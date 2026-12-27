# 按使用范围组织 API 模型

状态：implemented
类型：architecture
Owner：HTTP 路由与业务服务

## 问题

原有 `backend/api/entities` 同时存放单一路由的请求体和服务、队列共用的数据模型。
修改一个接口时经常需要跨目录查找定义，后台任务也要从 API 包导入业务数据结构。

## 决策

- 每组路由从同目录的 `schemas.py` 导入 HTTP 请求和响应模型。单个接口独用的模型也放在这里，路由文件负责参数绑定、调用服务和处理结果。
- [模型供应商](../../../../backend/api/router/models/schemas.py)集中定义目录和配置模型。[任务中心](../../../../backend/api/router/tasks/schemas.py)同时维护后台任务和定时计划的模型，知识库复用其中的任务详情。
- 服务直接使用的类型由业务模块定义，对应的路由 `schemas.py` 显式导出这些类型。服务、队列和 Worker 可以独立于 API 使用同一个定义。
- 例如，[扩展路由](../../../../backend/api/router/extensions/schemas.py)统一提供 Skill 和 Tool 模型。[技能服务](../../../../backend/services/extension_service/skills/service.py) 通过 `model_fields_set` 区分省略和显式传值。路由直接传入校验后的实例，保留局部更新语义。

## 替代方案

把请求体放在处理函数旁边能减少文件数量，但模型会散落在同组的多个路由文件中。
把业务共享模型也移到路由目录会让后台任务依赖 API。为同一份数据在两层分别建模又需要同步约束和默认值。

## 后果

Python 调用方需要更新导入路径。HTTP 路径、字段、默认值和响应结构保持不变。
增加路由时先在本组查找已有模型。多个领域共享的业务模型仍由[Agent](../../../../backend/services/agent_service/schemas.py)和[知识库](../../../../backend/services/knowledge_service/schemas.py)等模块维护。

## 验证

比较迁移前后 FastAPI 生成的 OpenAPI 文档，运行技能、会话、知识库及工作区测试。
[仓库检查](../../../../.github/workflows/scripts/check_repository.py) 限制业务模块导入 API，
[模型测试](../../../../test/unit/test_entity_schema_boundaries.py) 检查声明式校验约束。
