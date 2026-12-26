# 智能体管理页

状态：implemented
类型：simplification
Owner：Agent 管理接口与前端

## 问题

个人设置和智能体管理各有模型编辑器，技能分配与 MCP 示例分散在个人设置中。
使用者需要在智能体所在页面选择可用资源。

## 决策

智能体、模型供应商、技能和 MCP 统一在智能体页面管理。
个人设置保留常规和账户。模型供应商、技能沿用原来的权限与接口。
GET /api/agent/settings/mcp 只返回服务名称和角色分配，不加载工具或传输连接参数。
管理员通过 PUT /api/agent/{agent_id}/mcp 修改指定智能体的服务选择。
服务地址和请求头继续由部署方维护。

![智能体、模型、技能和 MCP 的管理入口](2026-12-26-agent-management.png)

## 替代方案

把整个连接配置写入智能体记录会复制凭据，也会让用户界面与常驻客户端的加载时机不一致。
仅移动本地示例则无法查看或变更实际分配。

## 后果

服务名必须来自启用列表。明确提交 null 表示使用全部服务，对应原有空列表语义。
拒绝空数组或无效名称，避免清空选择时扩大授权。
更新时锁定单个角色，只替换 mcps 字段。已有会话快照保持不变。

## 验证

- [服务名与管理员权限](../../../../test/integration/test_agent_catalog.py)
- [管理路由](../../../../test/unit/test_agent_session_api.py)
- [个人设置](../../../../frontend/src/layouts/MainLayout/components/Settings.test.tsx)
