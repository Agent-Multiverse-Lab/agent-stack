# 主会话的个人长期记忆

状态：implemented
类型：feature
Owner：[记忆服务](../../../../backend/services/agent_service/memory.py)、[账户记忆设置](../../../../frontend/src/layouts/MainLayout/components/AccountMemory.tsx)

## 问题

跨项目的偏好需要随用户保存。用户要能查阅、纠正、清空或关闭记忆，并确认工具实际更新了哪些行。
主会话和协作成员可以共用项目目录。允许通用文件工具或命令直接改写记忆会绕过开关、租约和用户编辑冲突检查。

## 决策

- [记忆表](../../../../migrate/versions/0078_user_memory.py)以账户 UID 为主键。没有记录的有效账户默认开启，正文为空。首次变更才创建记录。
- [本人接口](../../../../backend/api/router/identity/auth.py)通过 `GET /api/auth/me/memory` 读取正文、开关和版本。POST 使用当前版本提交开关或正文，空正文清空记忆。关闭仍允许本人整理，管理员没有代管入口。
- [仓储](../../../../backend/services/agent_service/repositories/memory.py)按账户行锁串行写入，检查版本，冲突返回 409。工具还核对顶层会话、Run、请求、Worker、开放执行记录及租约。取消、删除、过期或关闭后拒绝写入。
- 主会话构图时读取一次，按 UTF-8 边界截取转义后的前 24 KiB。正文仅作低信任参考，运行的系统提示不写回记忆。协作子会话和维护图不装配记忆。
- [更新工具](../../../../backend/services/extension_service/tools/builtin/memory.py)只接收新内容和可选精确原文。追加按空白归一化去重，纠正要求旧文本唯一匹配。两个参数各限 4 KiB，正文总量限 128 KiB。写入事务提交后返回状态、逻辑路径、行号和字节数。
- 用户明确要求才保存的规则通过工具说明和提示约束模型。服务端独立执行身份、作用域、开关和修改范围检查，不推断自然语言授权。

## 替代方案

将正文置于用户工作区便于预览，但命令沙箱和协作成员也能访问该目录。让账户和工具共用 PostgreSQL 中的一份正文，使权限检查、冲突检测和更新能在同一事务中完成。
仅保存在检查点会让其他会话读不到偏好，删除对话也会影响用户独立维护的记忆。

## 后果

`/agents/MEMORY.md` 是回执与账户编辑器共用的逻辑名称。没有额外的工作区文件副本。原有 `/memory/` 目录保留，只有启用记忆的主图继续挂载，不自动导入原有文件。
开关对后续构图生效，保存工具逐次复核。关闭或清空无法撤回已经发给模型的上下文，也不删除历史对话中的工具调用记录。
已有库在服务升级前执行迁移 `0078_user_memory`，上游为 `0061_parity_merge`。账户物理删除时级联删除记忆。存在记录时降级被拒绝，须先备份并处理正文与开关。

## 验证

- [主图及账户测试](../../../../test/integration/agent/test_user_memory.py)覆盖离线图调用、跨会话读取、跨账户拒绝、过期租约、关闭、版本冲突、字节上限与回执。
- [迁移测试](../../../../test/integration/agent/test_user_memory_migration.py)验证重复升级、账户删除级联以及含数据的降级保护。SQLite 无法验证 PostgreSQL 行锁竞争。
- [账户交互](../../../../frontend/src/layouts/MainLayout/components/AccountMemory.test.tsx)与[工具卡片](../../../../frontend/src/pages/chat/components/RememberMemoryTool.test.tsx)验证关闭时查看、切换账户、草稿冲突、清空确认和实时与历史展示。
