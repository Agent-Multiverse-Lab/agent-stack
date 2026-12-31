# PostgreSQL 业务库迁移

[初始版本](versions/0001_initial.py)在空库创建业务表和默认部门。
后续结构变更和必要的数据回填由 Alembic 按版本执行。[app-init](../backend/bootstrap/app.py) 统一运行 Alembic 和 LangGraph 的初始化，检查必需表并补齐共享预设。

空库和已采用新基线的数据库由 Compose 自动执行初始化。源码部署在启动服务前执行以下命令。

```bash
uv run --no-sync python -m backend.bootstrap.app
uv run --no-sync alembic current --check-heads
```

使用旧迁移链或已有业务表且未登记版本时，先按[存量库切换步骤](../docs/develop-guides/development.md#旧迁移链切换)核对结构和数据。

已有库升级 [0005_tool_execution](versions/0005_tool_execution.py) 前，请[停写、备份并检查重复工具编号](../docs/develop-guides/development.md#数据库迁移)。迁移会删除旧工具表，回退需要恢复升级前备份。

[0006_tool_declaration](versions/0006_tool_declaration.py) 按来源模型消息区分同一 Run 内的同号工具。已有同号异源记录时旧唯一索引无法恢复，详见[升级与回退](../docs/develop-guides/development.md#数据库迁移)。

## 增加迁移

从已升级到最新版本的独立开发库开始，修改 ORM 后创建下一个版本。以下命令使用示例编号和名称。

```bash
uv run --no-sync alembic revision --autogenerate --rev-id 0003 -m "add example column"
```

审阅生成的列、索引、默认值、约束和依赖顺序。自行补充重命名、数据回填和降级保护。
版本文件固定当时的结构，避免导入后续会变化的模型。保留单一 head，在隔离 PostgreSQL 上验证空库和上一版本升级。
初始版本拒绝降级到空库，跨基线恢复使用备份。

```bash
uv run --no-sync alembic heads
uv run --no-sync alembic upgrade head
uv run --no-sync alembic check
```
