# PostgreSQL 业务表统一使用 Alembic 基线

状态：implemented
类型：simplification
Owner：数据库基础设施、部署与迁移

## 问题

旧迁移链从已有业务表起步，空库需要先启动 Worker 建表再登记版本。
Worker 还承担历史列和索引的修补，空库初始化与存量升级容易产生不同结果。
PostgreSQL 健康检查只确认可以连接。共享表和预设由各进程分别初始化时，其他进程可能提前接收请求。

## 决策

[初始版本](../../../../migrate/versions/0001_initial.py)固定业务表、索引、外键、约束和默认部门。
空库与后续版本都在服务启动前执行 Alembic 升级。后续变更追加版本，基线独立于运行中的 ORM 定义。
[部署入口](../../../../backend/bootstrap/app.py)在业务库 advisory lock 内执行升级、检查业务表、初始化 LangGraph 并补齐内置供应商和固定 Agent。
LangGraph 在自己的连接上加锁并运行 Store 和检查点的迁移。两个库分别核对必需的物理表，允许同库的其他表共存。
持锁和等待使用自动提交连接与非阻塞会话锁，避免长事务或等待中的查询挡住 LangGraph 并发建索引。
[Compose](../../../../docker-compose.yml) 等待一次性服务 `app-init` 成功退出后才启动 API、两个 Worker 和沙箱服务。
源码部署执行同一入口。API 和两个 Worker 启动时仍核对业务库版本。

## 替代方案

保留旧链支持从历史版本直接升级，但无法消除空库对旧表的依赖。
启动时按 ORM 建表能减少部署步骤，却无法可靠地修改已有列或回填数据。
单独执行 Alembic 需要部署者控制启动顺序，也无法保证独立的 LangGraph 库和共享预设已就绪。

## 后果

旧链在 `0079_capabilities` 结束。存量库保留原代码用于升级和恢复，停写、备份、核对结构后才切换版本记录。
版本标记不会修复结构差异。基线禁止向下删除业务表，跨基线回退使用匹配的备份和旧代码。
各阶段独立提交。初始化失败时部署停止，修复原因后可以重跑，已有配置保留。表名核对无法发现列和索引差异。
详细步骤见[开发指南](../../development.md#数据库迁移)。旧链的[并行升级](../archived/2026-12-27-parity-migrations.md)
和[启动补表](../archived/2026-12-27-identity-bootstrap.md)仅供追溯。

## 验证

[离线测试](../../../../test/integration/test_database_baseline.py)验证版本链和 PostgreSQL DDL。
[隔离 PostgreSQL 测试](../../../../test/integration/services/test_database_baseline.py)核对空库升级、
重复执行、版本检查、业务数据保留和当前模型的一致性。
[部署集成测试](../../../../test/integration/services/test_app_init.py)覆盖并发部署、共享和独立 schema、预设写入和检查点缺表。
