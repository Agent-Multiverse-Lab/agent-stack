# 会话图片的生成、编辑和交付

状态：implemented
类型：feature
Owner：内置工具、模型服务、聊天页

## 问题

生成结果可能是短时签名链接，编辑输入可能携带定位信息或私有文件路径。
聊天记录需要可再次预览的文件，编辑不能覆盖原图，也不能把服务端凭据交给模型或浏览器。

## 决策

LeaderAgent 挂载 [generate_image 和 edit_image](../../../../backend/services/extension_service/tools/builtin/image.py)。
每次调用处理一张图片。生成接收文字和目标尺寸，编辑另需用户指定的工作区原图。
只有编辑工具向供应商发送图片。它在本地完整解码并按方向转正，清除元数据，再以 PNG 传输。

API 与 Worker 使用相同的 `IMAGE_MODEL`，取值为 [支持的供应商与型号](../../../../backend/services/model_service/image_models.py) 中的一项。
默认沿用 Stack 的千问配置，也可指定 `openai:gpt-image-1`。留空时阻止外发。
供应商设置仅在内置标识、地址、协议和部署选型匹配时返回可选的 `image_model_option`。
登录用户沿用已有平台共享设置权限，勾选该型号、配置密钥、启用供应商并保存。
勾选结果以 `image` 分类保存在原有模型清单中。远端聊天模型发现不负责授权图片调用。

[供应商适配器](../../../../backend/services/model_service/model_provider/image.py)每次查库确认当前型号和分类可用。
请求只发往固定 HTTPS 接口。OpenAI 只接受内嵌结果，千问签名下载只允许指定结果桶，
不携带请求密钥或 Cookie，不跟随重定向。工具参数不能指定地址、密钥、用户、会话或输出路径。

工具在请求前、交付前核对运行归属、租约和会话绑定。旧会话沿用本人共享目录。
读写通过 [WorkspaceFiles](../../../../backend/services/workspace_service/filesystem.py) 执行，拒绝越界路径和符号链接。
输入、转码和输出限 10 MiB，图片限 2000 万像素的单帧 PNG、JPEG 或 WebP。
校验通过后在 `/workspace/outputs` 排他创建随机文件，写入成功才登记交付物。
工具消息的 JSON 正文只含操作类型、虚拟路径和实际宽高。流式事件与历史回放使用同一格式。

[图片卡片](../../../../frontend/src/pages/chat/components/tool-results/ImageTool.tsx)只从成功的工具结果读取路径。
预览和下载共用[当前会话文件接口](../../../../backend/api/router/workspace/sandbox.py)，同一路径也出现在成果列表。
展开后才读取文件，关闭时中止未完成的请求并释放临时地址。预览重试只重新读取本地文件。

## 替代方案

Demo 的技能由沙箱脚本调用供应商。把密钥放入通用命令环境会扩大可读取凭据的范围。
把临时链接作为结果写入消息会让预览依赖签名有效期，还会产生浏览器向外部站点发起的请求。

## 后果

无需数据库迁移。文件生命周期独立于 Run，删除文件会使原卡片失去预览能力。
图片服务可能单独计费。超时或取消不保证供应商撤销处理，适配器不自动重试或换模型。
用户对原图外发的授权由 Agent 在调用前确认。后端强制执行会话和工作区范围，不解析自然语言授权。
供应商返回新域名时下载会被拒绝，须核对来源后再更新允许列表。

## 验证

- [工具调用、模拟供应商、租约、SQLite 归属查询及 HTTP 下载](../../../../test/integration/extension/test_image_tool.py)
- [设置页独立勾选与发现](../../../../frontend/src/pages/agent/components/ImageModelOption.test.tsx)
- [卡片预览、下载、历史消息与异常结果](../../../../frontend/src/pages/chat/components/tool-results/ImageTool.test.tsx)
