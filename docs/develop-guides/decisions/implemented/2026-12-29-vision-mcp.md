# 图像推理和地球观测工具的 MCP 边界

状态：implemented
类型：architecture
Owner：Extension、Agent Worker

## 问题

视觉推理和遥感计算占用内存与 CPU。测试时需要分别验证检测、语义分割和分类的并发与故障恢复。MCP 服务可供不同客户端使用，不能依赖某个 Agent 的用户目录或数据库。

## 决策

视觉 MCP 由独立项目管理源码、模型、镜像、网络、容器和升级。检测、语义分割、分类和地球观测分别提供 Streamable HTTP 端点。Agent Stack 的构建和启动均无需访问服务端项目、模型目录或 Docker 网络。

部署方使用现有 [MCP 工具发现和角色选择](2026-12-27-mcp-catalog.md)。服务名和 URL 由客户端配置。独立客户端直接调用工具，图片按 JSON Schema 的 `contentEncoding` 和 `contentMediaType` 声明传入。

[工作区图片工具](../../../../backend/services/extension_service/tools/builtin/call_image_mcp.py)负责把当前角色已挂载的公共 MCP 工具和本地工作区连接起来。它只接受明确指定的 Base64 图片字段。默认审批展示目标工具完整名称、文件路径和参数。沿用[本轮信任设置](2026-12-27-media-approval.md)。Worker 校验租约、绑定和文件，发送前和发布前复核执行身份。校验后的图片、报告整体发布到独立目录。工具消息保留摘要和产物引用。个人 MCP 不参与这条文件发送路径。

本项目的[两个 Skill](../../../../extensions/skills)描述如何选择视觉模型和调用 [Earth-Agent](https://github.com/opendatalab/Earth-Agent/tree/ca1dfaef750654331308a434966d307f1728fd90/agent/tools) 衍生工具。服务地址和命名前缀由部署方选择。

## 替代方案

在 Worker 加载六个模型会让推理与会话共享资源和故障。把工作区挂载给各个 MCP 会扩大跨用户的文件访问范围。使用服务名称触发文件读取会使普通同名连接意外获得文件发送能力。

## 后果

每类增加一个进程，Base64 传输增加内存和带宽成本，输入限于小图。服务端无工作区挂载，接收图片的端点可读取用户授权发送的图像及其元数据。已有服务、角色选择与 Skill 授权保持原有行为。模型训练数据限定适用场景，稳定性验证不代表遥感精度。

## 验证

[集成测试](../../../../test/integration/extension/test_vision_mcp.py)用临时 MCP 回显工具覆盖审批、文件边界和撤销执行。按[接入说明](../../vision-mcp.md)显式传入端点与样图后，可验证真实模型及波段计算的文件交付。
