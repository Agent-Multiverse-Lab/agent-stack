# 项目绑定工作目录

状态：implemented

类型：architecture

Owner：Workspace、会话服务与 React

## 问题

用户需要在同一项目的多个会话中复用资料。原先项目只用于分组，个人文件面板依赖最近的会话，移动分组后无法稳定定位已有文件。

## 决策

登录用户的工作区位于 `USER_DATA_DIR/shared/<uid>/workspace`。Compose 将 `./docker/volumes/agent-stack/threads` 挂到 API 和 Agent Worker 的 `/app/user-data`。文件面板和 Agent 使用 `/home/user/workspace` 下的虚拟路径。宿主机路径不参与客户端授权。

- 手动项目保存用户所选已有文件夹的相对路径，例如 `projects/<project_name>`。多个项目可共用同一文件夹，界面提示共享。改名只改变项目标题。
- 普通对话创建独立隐式项目，目录为 `agents/tasks/<上海日期>/<任务名>`。任务名使用首条文本的前四个英文或数字词和项目 ID 前六位，含汉字时使用 `new-chat` 前缀。已绑定或已占用的路径会被跳过。
- 会话通过非空的 `(uid, project_id)` 外键绑定项目。子会话继承发起会话的归属。用户需要在其他项目中工作时，在目标项目新开对话。
- 个人面板无需会话。聊天面板和交付物限制在当前项目。宿主文件工具可以读取本人工作区其他资料，只能在当前项目内写入。目录操作逐层打开文件描述符，不跟随符号链接。
- 消息附件先经过原有对象存储和消息授权。Worker 按提交的附件顺序写入 `uploads/<file_id>/<文件名>`，再把路径交给模型。重试保留已修改的同名文件。交付物建议写入 `outputs/`，由 `present_artifacts` 校验后登记，下载时再次鉴权。
- 创建会话、提交运行、Worker 执行和访问文件时检查目录。目录丢失时保留历史，暂停运行并提示恢复。恢复原路径后可以重试。删除项目会归档相关会话并保留文件，有活动轮次或排队请求时拒绝删除。

![在个人工作区中选择项目文件夹](assets/project-workspace.png)

## 替代方案

按显示名称推算路径会使改名影响文件定位。每个会话各存一份会导致项目资料重复上传。这里让项目保存相对路径，显示名称、文件夹名和项目 ID 分别维护。

## 后果

- 需要新数据库或项目与会话表均为空的基线库。迁移 `0045_project_workdir` 遇到已有项目或会话会停止，不转换或删除旧数据。工作区需要单独持久化并备份。
- 本阶段替代[工作区与命令执行分离](2026-12-08-sandbox-service-separation.md)中的文件定位约定。会话容器尚未按项目挂载，聊天不注册 Shell 工具。独立沙箱服务和技能授权流程保持各自现有实现。

## 验证

[项目接口和迁移](../../../../test/integration/test_chat_projects.py)、[文件工具](../../../../test/integration/test_composite_backend.py)、[附件与运行](../../../../test/integration/test_agent_run_request_service.py)和[项目导航](../../../../frontend/src/components/chat-projects.test.tsx)覆盖主要边界。手动步骤见[开发指南](../../development.md#项目工作区)。
