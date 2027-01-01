# 知识库的 FastMCP 服务端

状态：implemented
类型：architecture
Owner：backend/api

## 问题

[单库只读入口](2026-12-27-knowledge-mcp.md)手工注册 SDK 的工具列表和调用处理器，并管理 HTTP 会话。
接入 FastMCP 时，需要继续支持已签发的密钥、现有客户端和已发布的五个工具。

## 决策

[入口](../../../../backend/api/knowledge_mcp.py)使用独立 FastMCP 3 的服务端组件。
FastAPI 的[生命周期](../../../../backend/api/lifespan.py)负责启动和关闭同一个无状态 HTTP 应用。
仅精确路径 `/api/mcp` 接受单库密钥。入口检查 Origin、Host 和密钥，向工具传递本次请求的授权摘要。
FastMCP 会额外允许回环地址，因此继续使用 SDK 的 Host 校验器执行部署方的原始白名单。

[知识库服务](../../../../backend/services/knowledge_service/mcp.py)仍负责严格校验、管理权限和慢操作后的授权复查。
FastMCP 通过同一组模型发布参数定义，返回文本和结构化结果。工具失败时只返回业务提示。

## 替代方案

保留底层 Server 可以减少依赖，但要继续分别维护协议回调和传输生命周期。
FastAPI 0.170.4 的 `app.mcp()` 需要 FastMCP 4 和 MCP SDK 2。
项目出站调用依赖的 LangChain 适配器要求 SDK 1，故将出站客户端迁移留作独立决策。

## 后果

无需修改密钥存储、管理端和客户端连接地址。初始化响应可包含 FastMCP 的附加能力与工具元数据。
服务端依赖要求 Starlette 1.x，升级时同时验证 REST 接口和权限边界。
FastMCP 会独立读取环境文件。测试入口为它指定空设备，避免加载开发目录的配置。

## 验证

[协议测试](../../../../test/integration/knowledge/test_knowledge_mcp.py)使用 SDK 客户端核对工具参数、两种返回格式和无状态会话。
并发请求使用同一检索条件和不同密钥，验证各自只能读取授权库的文件。
[端到端测试](../../../../test/e2e/api/test_knowledge_mcp.py)通过真实 API 和临时 PostgreSQL 验证签发、调用和撤销。
[环境测试](../../../../test/unit/test_suite_environment.py)验证开发目录的配置不会进入普通测试。
