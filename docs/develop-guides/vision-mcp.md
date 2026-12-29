# 接入外部视觉 MCP

检测、语义分割、分类和地球观测均由外部服务提供。主项目通过已有的[公共 MCP 目录](decisions/implemented/2026-12-27-mcp-catalog.md)发现工具。服务的启动、权重和并发测试由服务方维护。

## 连接已有服务

1. 从服务方获取所需的 Streamable HTTP 地址。用 API 和 Agent Worker 实际可访问的地址测试 `tools/list`。容器内的 `127.0.0.1` 指向容器自身，跨网络部署可使用具备认证和 TLS 的可信网关。
2. 通过现有的 `MCP_SERVERS` 部署设置登记连接，保留其他条目。API 和 Agent Worker 使用相同的连接设置。重启后从 MCP 目录为角色选择服务。连接名由部署方指定。项目没有预置视觉服务地址。
3. 安装[图像分析](../../extensions/skills/yolo-vision/SKILL.md)和[地球观测](../../extensions/skills/earth-observation/SKILL.md)两个 Skill。可以分别上传清单并授权，或将两个目录复制到部署的内置 Skill 根。详见[安装指南](development.md#skill-安装与运行验证)。

## 验证一次文件交付

将测试图放到当前项目目录后，可以发送以下请求。

> 对 /workspace/bus.jpg 分别用 YOLO26 Nano 和 Small 检测，阈值 0.25。对比目标数量，给出两份检测预览和 JSON 报告。

[call_image_mcp](../../backend/services/extension_service/tools/builtin/call_image_mcp.py) 接受本轮已挂载的公共 MCP 工具。图片字段需在 JSON Schema 中声明 `contentEncoding: base64` 和 `contentMediaType: image/*` 或具体图片类型。通过 `files` 指定一至两张工作区单帧图片，每张最多 8 MiB、800 万像素。其余参数放在 `arguments`。数列工具直接调用。

默认在传输前展示工具名、路径与参数供审批。显式信任本轮工具调用时沿用该设置。文件按原始字节发送，可能包含位置信息等元数据。检查返回的报告和图片路径，产物在当前工作区的 `/workspace/outputs/vision/` 下按调用分别保存。详见[决策记录](decisions/implemented/2026-12-29-vision-mcp.md)。

## 运行集成测试

离线用例用临时 MCP 服务验证审批、工具发现、越权拒绝和文件交付。

```bash
uv run --no-sync python -m pytest -q test/integration/extension/test_vision_mcp.py
```

真实服务用例使用 [Ultralytics 的 bus.jpg 样图](https://github.com/ultralytics/ultralytics/blob/main/ultralytics/assets/bus.jpg)和四个独立端点。该用例只在测试进程读取下列两个变量。将示例地址替换为可访问的测试地址。测试根据工具声明枚举模型并校验六份报告、检测类别、分割掩膜、分类结果以及 NDVI 到单波段统计的交付。

```bash
VISION_TEST_IMAGE=./bus.jpg \
VISION_TEST_URLS='{"detect":"https://detect.example.org/mcp","semantic":"https://semantic.example.org/mcp","classify":"https://classify.example.org/mcp","earth":"https://earth.example.org/mcp"}' \
uv run --no-sync python -m pytest -q test/integration/extension/test_vision_mcp.py
```
