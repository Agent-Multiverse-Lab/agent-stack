# 主会话的个人长期记忆

状态：implemented
类型：feature
Owner：[记忆服务](../../../../backend/services/agent_service/memory.py)、[账户记忆设置](../../../../frontend/src/layouts/MainLayout/components/AccountMemory.tsx)

## 问题

跨项目的偏好需要随用户保存。用户要能查阅、纠正、清空或关闭记忆，并确认工具实际更新了哪些行。
主会话和协作成员可以共用项目目录。允许通用文件工具或命令直接改写记忆会绕过开关、租约和用户编辑冲突检查。

## 决策

- [记忆表](../../../../backend/infrastructure/database/models.py)以账户 UID 为主键。没有记录的有效账户默认开启，正文为空。首次变更才创建记录。
- [本人接口](../../../../backend/api/router/identity/auth.py)通过 `GET /api/auth/me/memory` 读取正文、开关和版本。POST 使用当前版本提交开关或正文，空正文清空记忆。关闭仍允许本人整理，管理员没有代管入口。
- [仓储](../../../../backend/services/agent_service/repositories/memory.py)按账户行锁串行写入，检查版本，冲突返回 409。工具还核对顶层会话、Run、请求、Worker、开放执行记录及租约。取消、删除、过期或关闭后拒绝写入。
- 主会话构图时读取一次，可选排序后按 UTF-8 边界截取转义后的前 24 KiB。正文仅作低信任参考，运行的系统提示不写回记忆。协作子会话和维护图不装配记忆。
- [更新工具](../../../../backend/services/extension_service/tools/builtin/memory.py)只接收新内容和可选精确原文。追加按空白归一化去重，纠正要求旧文本唯一匹配。两个参数各限 4 KiB，正文总量限 128 KiB。写入事务提交后返回状态、逻辑路径、行号和字节数。
- 用户明确要求才保存的规则通过工具说明和提示约束模型。服务端独立执行身份、作用域、开关和修改范围检查，不推断自然语言授权。

## 可选 Mem0 索引

Worker 同时配置 `MEM0_BASE_URL`（例如 `https://api.mem0.ai`）、`MEM0_API_KEY` 和
`MEM0_ALLOWED_UIDS`（经同意接入的账户 UID，以英文逗号分隔）才启用。使用独立的 Mem0 v3 项目。
默认保持本地读取。启用前确认服务商的数据留存和清理安排。

- 工具提交变更后将 UID 和本次明确保存的文本发送给 add，关闭推断。既有数据和账户编辑器内容不批量上传。
- 普通聊天构图通过身份和开关检查且正文非空时，search 接收 UID 和本次问题前 2048 个字符。
  最多五条同 UID 命中可提前排列本地完整段落（以双换行分段）。恢复执行沿用本地读取。
- 每次请求限时三秒，失败保留本地结果，不重试。选择可选索引使账户修订、关闭和冲突检查仍由 PostgreSQL 管理。
  直接将远端结果拼入提示会导致用户删除的内容重新出现。
- 修改、清空、注销或关闭不会删除 Mem0 的副本。运营方须单独清理远端数据。删除后无法匹配当前正文的记录不参与排序。

## 替代方案

将正文置于用户工作区便于预览，但命令沙箱和协作成员也能访问该目录。让账户和工具共用 PostgreSQL 中的一份正文，使权限检查、冲突检测和更新能在同一事务中完成。
仅保存在检查点会让其他会话读不到偏好，删除对话也会影响用户独立维护的记忆。

## 后果

`/agents/MEMORY.md` 是回执与账户编辑器共用的逻辑名称。没有额外的工作区文件副本。原有 `/memory/` 目录保留，只有启用记忆的主图继续挂载，不自动导入原有文件。
开关对后续构图生效，保存工具逐次复核。关闭或清空无法撤回已经发给模型的上下文，也不删除历史对话中的工具调用记录。
账户物理删除时级联删除记忆。跨基线恢复按[数据库迁移](../../development.md#数据库迁移)使用一致备份。

## 验证

- [Mem0 离线测试](../../../../test/unit/agent/test_mem0_index.py)覆盖启用条件、账户隔离、失效记录、写入和超时。

- [主图及账户测试](../../../../test/integration/agent/test_user_memory.py)覆盖离线图调用、跨会话读取、跨账户拒绝、过期租约、关闭、版本冲突、字节上限与回执。
- [基线测试](../../../../test/integration/services/test_database_baseline.py)验证重复升级、账户删除级联和降级保护。
- [账户交互](../../../../frontend/src/layouts/MainLayout/components/AccountMemory.test.tsx)与[工具卡片](../../../../frontend/src/pages/chat/components/RememberMemoryTool.test.tsx)验证关闭时查看、切换账户、草稿冲突、清空确认和实时与历史展示。
