# 仓库协作指南

## 按任务读取

| 任务 | 入口 |
| --- | --- |
| 架构与模块边界 | [README.md](README.md)、[ARCHITECTURE.md](ARCHITECTURE.md) |
| 启动、迁移、部署与验证 | [开发指南](docs/develop-guides/development.md)、[CI](.github/workflows/ci.yml) |
| Web 前端（`frontend/`） | [frontend/AGENTS.md](frontend/AGENTS.md) |
| 文档维护（`docs/`） | [文档规范](docs/develop-guides/documentation-guidelines.md) |
| 跨模块设计取舍 | [决策记录](docs/develop-guides/decisions/README.md) |
| 提交与 PR | [CONTRIBUTING.md](CONTRIBUTING.md) |

## 硬约束

- 仅按需读取与当前任务相关的入口文档。
- 涉及持久状态、生命周期、权限或公开契约的非平凡改动，先说明影响与方案，并在决策记录中保留取舍。
