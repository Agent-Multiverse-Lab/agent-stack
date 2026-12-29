# 个人 MCP 服务、凭据和运行身份

状态：implemented
类型：feature
Owner：MCP 扩展、智能体执行图与智能体管理页

## 问题

[部署服务目录](2026-12-27-mcp-catalog.md)按角色分配服务，Worker 在进程内复用工具并向 Redis 发布发现清单。
个人服务需要使用发起本次运行的用户身份。两个人可以使用相同的服务标识、不同的租户变量和不同的密钥。

## 决策

- 登录用户通过[个人接口](../../../../backend/api/router/extensions/personal_mcp.py)管理自己的连接。读取、修改、测试、授权和删除都由当前身份决定归属，管理员也只操作本人数据。
- [0065 迁移](../../../../migrate/versions/0065_personal_mcp.py)在 PostgreSQL 建立 `personal_mcp`，主键为用户 UID 和服务标识。编辑与控制操作提交修订号，过期操作返回冲突。同一用户最多保留 16 个服务，限制每次构图的发现开销。
- 服务名、说明、标识、地址、认证方式、环境变量名和对应请求头是可回读的元数据。密钥只填在凭据和变量值输入框。Bearer、API Key、变量值、OAuth 授权事务与令牌复用 `MODEL_CREDENTIAL_KEY` 加密。API 和 Worker 使用相同密钥。
- [我的连接](../../../../frontend/src/pages/agent/components/extensions/PersonalMcpList.tsx)只显示配置状态。留空沿用同一目标和同一映射的旧值，删除变量行清除该值。改变地址、传输、认证方式或认证头时需要重新填写。变量只映射到当前连接的独立 `X-` 请求头，宿主机和沙箱环境保持原样。
- 保存配置后先测试再启用。测试只初始化并分页读取工具，允许在停用时执行。失败时显示重试，停用保留凭据，断开清除凭据、变量和待完成的授权。删除清除整条记录。已发出的请求不回滚。
- 主智能体和子智能体都按运行 UID [独立发现工具](../../../../backend/services/extension_service/mcp/personal_runtime.py)。空选择包含本人启用的服务，显式服务选择继续限制范围。个人工具使用 `pmcp-<标识>_<工具名>`，不写入全局工具表、角色配置或共享发现清单。每次出站前重新检查用户启用状态、配置、修订号、连接开关和目标，再取凭据。
- 远端 401 只清除仍属于被拒绝版本的令牌。权限不足、网络异常和协议错误保留凭据，工具调用失败返回固定提示，其他个人服务仍能使用。手动连接检查失败后重新测试并启用。

## 部署边界

API 与 Worker 读取相同的 `MCP_PERSONAL_ENDPOINTS` JSON 对象。默认空对象关闭个人出站。每个键为获准的完整 HTTPS 地址，值为该端点的可选能力。下例展示三种登记方式，实际使用时替换示例域名及客户端标识。

```json
{
  "https://docs.example.test/mcp": {},
  "https://events.example.test/sse": {
    "sse_post_url": "https://events.example.test/messages"
  },
  "https://reports.example.test/mcp": {
    "client_id": "example-public-client",
    "app_origin": "https://app.example.test",
    "authorize_url": "https://auth.example.test/authorize",
    "token_url": "https://auth.example.test/token",
    "scope": "mcp.read"
  }
}
```

地址使用标准 HTTPS 端口，排除用户信息、查询串和片段。Streamable HTTP 固定访问登记地址，SSE 的消息地址限定为同源登记路径并允许会话参数。连接复用[公网地址校验与 DNS 固定](../../../../backend/services/knowledge_service/url_fetcher.py)，关闭环境代理与重定向。个人配置不接收命令、进程参数、stdio 或 WebSocket。

[OAuth](../../../../backend/services/extension_service/mcp/personal_oauth.py) 使用预注册公共客户端、授权码和 PKCE S256，仅支持 Streamable HTTP。示例回调为 `https://app.example.test/agent?tab=mcp&personal=1`。浏览器标签页核对 state，当前登录用户在五分钟内提交授权码。服务端核对本人、客户端和修订，成功后替换凭据并使旧回调失效。到期前在个人连接行锁内刷新令牌。

## 替代方案与后果

将个人参数并入部署配置会让全局工具缓存持有某位用户的身份。允许用户任意填写端点、动态注册客户端或启动本地命令会扩大服务端的网络与执行权限。固定登记的方式要求管理员提前批准远端和 OAuth 端点，并在两类进程中同步配置。服务提供方会收到对应的凭据、变量和工具参数，部署方需核实其可信性。降级前先备份并清空个人服务。

## 验证

[后端离线协议测试](../../../../test/integration/extension/test_personal_mcp.py)使用 SQLite 和内存 HTTP 传输验证归属、密文、网络限制、主子智能体装配、撤权和授权轮换。[前端交互测试](../../../../frontend/src/pages/agent/components/extensions/PersonalMcpList.test.tsx)验证提交、保留与替换、授权返回、危险操作确认和安全重试。
