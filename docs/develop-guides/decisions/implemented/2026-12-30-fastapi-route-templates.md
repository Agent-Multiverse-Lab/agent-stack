# FastAPI 路由模板与个人密钥授权

状态：implemented
类型：bug-fix
Owner：backend/api

## 问题

FastAPI 0.170.4 保留被包含路由的原始声明。直接读取 `scope["route"].path` 时可能缺少上级前缀。
个人密钥在入口和依赖中都要做精确匹配，缺少前缀会误拒已授权请求。诊断接口也会把自己的访问记录写回事件列表。

## 决策

[路由模板](../../../../backend/api/route_template.py)优先取当前请求的有效路由上下文。直接注册到应用的路由仍使用原始声明。
[个人密钥](../../../../backend/api/dependencies/auth.py)按方法和完整模板复核原有白名单。缺少模板时拒绝访问。
[诊断中间件](../../../../backend/api/middleware/diagnostics.py)只记录模板，排除诊断接口自身。未匹配的请求不生成诊断事件。
保留现有知识库 MCP 入口和 MCP SDK 1.x，独立服务通过 Streamable HTTP 互通。

## 替代方案

按实际 URL 复核会丢失最终匹配的模板信息，诊断输出也可能带入路径参数。
手工拼接前缀需要跟踪每次路由挂载，同一组路由在不同前缀下复用时容易出错。

## 后果

有效路由上下文依赖 FastAPI 的 ASGI 实现，升级时需要复查。
框架可将 HEAD 请求分派给 GET 处理器。个人密钥仍按显式方法授权。
OpenAPI 为六处上传文件补充二进制格式标注，接口路径保持不变。

## 验证

运行[个人密钥测试](../../../../test/integration/identity/test_personal_api_keys.py)、[凭据边界测试](../../../../test/integration/identity/test_credential_boundaries.py)和[诊断测试](../../../../test/integration/test_diagnostics.py)。
检查合法请求、过期凭据、越权访问、直接注册和嵌套路由。相同路由在不同前缀下应返回各自的完整模板。
