# 内置工具目录的只读范围

状态：implemented
类型：feature
Owner：工具扩展与智能体管理页

## 问题

用户需要按名称和配置要求查找已注册的工具，确认调用参数。
工具实例的运行时元数据允许携带任意字段，直接返回可能泄露凭据。

## 决策

智能体管理页的工具标签按需读取 [GET /api/system/tools](../../../../backend/api/router/extensions/tools.py)。
目录和选项接口沿用登录校验，面向所有登录用户。目录列出进程内注册的工具，
不代表某个智能体或会话拥有调用权限，也不连接 MCP 服务或执行工具。

[目录服务](../../../../backend/services/extension_service/tools/service.py)从登记的展示信息读取名称和配置说明。
说明只写配置方式和环境变量名。调用参数取自工具公开的调用结构，
仅展示名称、类型、说明和必填标记，省略运行时注入项和默认值。
保留响应中的 `metadata` 字段并固定返回空对象。目录及选项的展示名缺省时使用工具标识。

## 替代方案

仅在页面隐藏运行时元数据仍会把凭据传给浏览器。按字段名过滤难以覆盖嵌套值和新增字段。
直接删除 `metadata` 会影响要求该字段存在的客户端。

## 后果

扩展作者通过 `ToolMetadata.display_name` 提供展示名。未指定分类的工具归入内置工具。
页面从当前响应生成可选分类，搜索与筛选在本地完成，刷新时重新读取注册表。

## 验证

- [登录、分类和响应边界](../../../../test/integration/extension/test_tool_catalog.py)
- [搜索、详情与请求生命周期](../../../../frontend/src/pages/agent/components/extensions/ToolCatalog.test.tsx)
