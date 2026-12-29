# 个人 API 密钥与只读调用

状态：implemented
类型：feature
Owner：[凭据服务](../../../../backend/services/identity_service/personal_keys.py)、[授权入口](../../../../backend/api/middleware/auth.py)、[密钥设置](../../../../frontend/src/layouts/MainLayout/components/SettingsApiKeys.tsx)

## 问题

集成方需要读取公开智能体目录或检索个人知识库。登录 JWT 还能访问账号设置和其他产品功能，且管理员权限取决于账号身份。直接向集成方提供登录凭据会一并授予这些能力。

## 决策

[管理接口](../../../../backend/api/router/identity/personal_keys.py)位于 `/api/auth/me/api-keys`，只接受登录 JWT。管理员和普通成员都只能管理本人当前密码版本下的密钥。设置页预填 30 天后的本地时间，可以改为其他未来时间或清空为永不过期。API 接受带时区的时间，按 UTC 存储。

服务端生成 32 字节随机值，编码后加上 `amk_` 前缀。数据库保存 SHA-256 摘要和用于辨认的短前缀。只有成功创建的响应含明文，并标记 `Cache-Control: no-store`。明文只保留在弹窗中，手动复制才写入剪贴板。相同用户的创建请求标识只允许签发一次，重试返回 409。若响应丢失，刷新列表核对名称和前缀，撤销未保存的密钥后重新创建。

调用方在 HTTPS 请求头中使用 `Authorization: Bearer <API_KEY>`。每把密钥同时只有一项权限。OpenAPI 按相同的允许列表标明适用操作。Swagger 不在浏览器中持久保存授权输入，刷新后需要重新填写个人密钥或 JWT。

| 权限 | 允许的操作 | 可读取的数据 |
| --- | --- | --- |
| `agents` | `GET /api/v1/agents/` | 已启用的公开智能体目录 |
| `knowledge` | `GET /api/v1/knowledge/tools/list_kbs` | 本人启用中的个人库标识和名称 |
| `knowledge` | `POST /api/v1/knowledge/tools/query_kb` | 本人个人库的命中文本、文件标识、文件名与分数 |

[知识库查询](../../../../backend/api/router/public_v1/personal_knowledge.py)只接受库标识、查询和可选条数，例如 `{"kb_id":"example","query":"采购条款","limit":5}`。服务按密钥所有者的 UID 读取库并排除受管库。查询沿用目标库的检索配置，可能调用已配置的外部知识源、向量化或重排服务。

[鉴权依赖](../../../../backend/api/dependencies/auth.py)复核实际路由和请求方法。[仓储](../../../../backend/services/identity_service/key_repository.py)在数据库锁定凭据并检查账号启用状态，凭据服务核对密码版本、有效期与权限。鉴权通过就记录上次使用时间并释放锁，后续业务失败也保留这次使用记录。账号、密钥管理、会话、工作区和管理接口均不接受个人密钥，未列出的新接口默认拒绝。

## 替代方案

- 复用整个会话 API 会开放历史会话、工具和消息提交，超出目录读取需求。APP 终端用户需要独立的身份与资源归属。
- 允许凭请求标识重放明文能降低响应丢失的恢复成本，但会提供再次获取完整凭据的途径。保留请求标识和撤销记录可以阻止重复签发。

## 后果

停用、启用、改权限和永久撤销从下一次鉴权起生效，已经通过鉴权的请求可以完成。账号停用期间所有密钥不可用，恢复账号后有效密钥可以继续使用。改密和 JWT 签名密钥轮换会改变密码版本，旧密钥失效并从当前列表移除。

存量库升级至包含[迁移 0067](../../../../migrate/versions/0067_personal_api_keys.py)的版本。迁移接续 `0061_parity_merge`，只新增独立表。降级会删除所有个人密钥和撤销记录，需事先通知集成方并安排重新签发。

## 验证

- [离线 HTTP 测试](../../../../test/integration/identity/test_personal_api_keys.py)通过 SQLite 运行迁移、签发和鉴权，检查真实路由输出、越权拒绝、失效条件及重试。知识源换成固定响应，未覆盖真实 PostgreSQL 行锁竞争。
- [设置交互测试](../../../../frontend/src/layouts/MainLayout/components/SettingsApiKeys.test.tsx)覆盖单次展示与复制、切换身份、变更权限、失败状态、刷新和撤销确认。
