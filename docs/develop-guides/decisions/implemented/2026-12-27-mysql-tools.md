# 会话中的 MySQL 只读报表工具

状态：implemented
类型：feature
Owner：内置工具、Agent 执行图和聊天工具卡片

## 问题

用户需要先了解允许读取的表和字段，再让 Agent 汇总报表。模型提供的连接信息、任意 SQL
和全员共享的数据库账号都会扩大访问范围。会话中还需要区分空结果、截断、拒绝与失败。

## 决策

部署方通过 `MYSQL_REPORT_SOURCE` 向 API 和 Agent Worker 提供同一份只读数据源配置。
默认关闭，配置变更需重启相关进程。配置是单个 JSON 对象，示意值如下。

```json
{"host":"reports.example.invalid","port":3306,"database":"reports","user":"report_reader","password":"<secret>","allowed_uids":["<uid>"],"tables":["sales_summary"]}
```

使用 MySQL 8 专用账号，在数据库上要求 TLS，仅向它直接授予指定报表的 SELECT 权限。
驱动使用系统信任链，可通过 `ca_file` 指定服务端可读的 CA 文件。所有获准用户共享同一组表和可读列，
按需用脱敏报表视图限定字段与行。库、表、字段标识符支持字母、数字与下划线，以字母或下划线开头。

[工具目录](../../../../backend/services/extension_service/tools/service.py)公开名称和参数说明。
[主 Agent](../../../../backend/services/agent_service/buildin/leader/agent.py) 与 [子 Agent](../../../../backend/services/agent_service/buildin/subagents/subagent_graph.py)
按运行用户 UID 装配工具。[执行端](../../../../backend/services/extension_service/tools/mysql_report.py)每次复核授权，
拒绝缺失或无效配置、非白名单对象、系统库和超出 USAGE、SELECT 的授权，包括角色和转授权。
主机、凭据及用户身份均不属于调用参数。驱动异常只返回稳定的错误提示。

[列举表、查看结构和查询](../../../../backend/services/extension_service/tools/builtin/mysql.py)共用独立连接、
只读事务、服务端 5 秒查询限制与 10 秒调用等待上限。线程中的驱动操作还受连接与读写超时约束。
元数据查询固定限定库表。[查询编译器](../../../../backend/services/extension_service/tools/mysql_select.py)仅重建
单表 SELECT，支持列选择、聚合、简单筛选、分组和排序。值通过驱动绑定，分页统一使用工具参数。
连续查询需按唯一键排序，各次调用之间没有一致性快照。

## 替代方案

让技能脚本接收连接串会把凭据带入工具参数和执行环境。仅检查 SQL 前缀难以限制函数、跨库和文件操作。
采用受限语法和部署方维护的报表视图，代价是多表关联等复杂计算需预先在数据源中准备。

## 后果

工具参数、返回数据和错误状态沿用现有会话与检查点，获准的结果会发给模型。撤销授权不会清除历史消息。
部署方需确认数据允许进入上述范围。连接配置不进入会话，不增加 HTTP 接口、数据库表或迁移。

每次最多返回 50 行、32 列、24 KiB，单元格最多展示 512 个字符，二进制值省略。
[聊天卡片](../../../../frontend/src/pages/chat/components/tool-results/MysqlResult.tsx)只在已返回的行内翻页，
显示截断提示和下一次调用的偏移量。超出偏移量上限时需缩小查询范围。

## 验证

- [工具节点和离线驱动替身](../../../../test/integration/extension/test_mysql_tools.py)覆盖身份注入、拒绝访问、受限语法、事务、超时及回执上限。
- [聊天交互测试](../../../../frontend/src/pages/chat/components/tool-results/MysqlResult.test.tsx)覆盖流式和历史回执、翻页、空状态及失败展示。
- 离线测试无法确认真实 MySQL 的 TLS 配置、授权输出、执行计划或服务端超时行为。
