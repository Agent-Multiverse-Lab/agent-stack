# 单库只读 MCP 接入

## 背景

外部 MCP 客户端需要检索指定知识库和阅读已发布原文。每个客户端应能单独失效。把网页登录凭据交给客户端会同时开放账号的其他操作，按账号动态授权全部可见库也会使已有客户端读到未来新增的库。

## 决定

在个人知识库详情和具有管理权限的目录卡片中提供「MCP 接入」。管理端使用登录身份访问 `/api/knowledge/bases/{kb_id}/mcp-keys`。GET 列出未过期凭据的名称、短前缀、时间和撤销 ID。POST 接受 `name` 和 `ttl_days`（1 至 365 天，默认 30），只在启用的库签发，响应含一次性可见的明文。DELETE 追加 `/{key_id}`，允许当前库管理者撤销该库任一客户端的密钥。客户端更换时可先新增，再逐个撤销旧密钥。

迁移 `0063_knowledge_mcp` 新增 `knowledge_mcp_key`。每条授权绑定单库及签发者，保存随机凭据的 SHA-256 摘要和显示用前缀。撤销会删除记录，删除库或签发者时级联删除。到期自动拒绝使用。停用账号、停用库或失去管理权会阻止访问，恢复后未撤销且未过期的密钥可再次使用。回滚迁移会删除全部授权。

## 接入与边界

使用 Streamable HTTP 连接当前实例的 `/api/mcp`，请求头为 `Authorization: Bearer <MCP 密钥>`。远程接入应使用 HTTPS，管理员在 `KNOWLEDGE_MCP_ALLOWED_HOSTS` 中加入反向代理实际转发的 Host 和端口，逗号分隔，重启 API 后生效。默认允许本机与容器服务名 `api`。服务拒绝携带浏览器 Origin 的请求。不要在 URL、故障报告或日志中放入密钥。

传输层仅在精确路径接收 `kbmcp_` 凭据。SDK 会话为无状态，每个请求重新检查密钥、签发者的当前管理权限和库状态。慢查询返回前复查授权。读取本地原文前后还要复核发布代次和修订。权限与现有会话内 Agent 选库机制相互独立。

1. 调用 `list_kbs` 并传入 `include_capabilities: true` 获取唯一可见的库和文件能力。
2. 调用 `query_kb`，传入 `kb_id` 和 `query_text`，按需使用 `file_name`。检索沿用库配置，可能调用配置的嵌入、重排或外部连接器。
3. 本地库可用 `search_file` 搜索已发布文件名，`find_kb_document` 在正文定位，`open_kb_document` 按行阅读。原文读取沿用 4 MiB 上限。飞书支持校验空间后打开 Docx，其他外部连接只提供检索。

## 验证

`test/unit/knowledge_contracts/test_knowledge_mcp.py` 用内存数据库与真实 ASGI、MCP 协议验证密钥隔离、跨库拒绝、撤销、降权、过期和文档窗口，模型与对象存储使用离线替身。前端 `KnowledgeMcpDialog.test.tsx` 和 `KnowledgeCatalog.test.tsx` 验证签发、复制、关闭后隐藏、撤销确认和管理权限。
