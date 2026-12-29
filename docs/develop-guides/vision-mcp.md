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

## 长程 E2E

[测试入口](../../test/e2e/earth_bench.py)使用 [Earth-Bench V2](https://huggingface.co/datasets/LvZTTTT/Earth-Bench-V2/tree/main/data/question125) 第 125 题的原始波段。该子集来自 [Earth-Agent](https://arxiv.org/abs/2509.23141) 和 [Earth-Agent-Pro](https://arxiv.org/abs/2609.12533)。[原始标注与发布文档许可](https://huggingface.co/datasets/LvZTTTT/Earth-Bench-V2/blob/main/LICENSE)为 CC BY-NC 4.0。本用例增加了分批、事件重连和跨轮回忆，单独评估工程稳定性与数值正确性。

| 需要准备 | 如何提供 |
| --- | --- |
| 测试环境 | 独立的 API、Agent Worker、PostgreSQL 和 Redis。API 与 Worker 均开启 `ENABLE_RUN_QUEUE=true`。默认 API 为 `http://127.0.0.1:5050`，可用 `--base-url` 替换 |
| 登录身份 | 使用专用普通用户，传 `--email` 后交互输入密码，或通过 `AGENT_STACK_SMOKE_TOKEN` 提供登录令牌 |
| 真实模型 | 服务端启用支持工具调用的模型并配置供应商密钥。客户端通过 `--model-spec` 或 `AGENT_STACK_SMOKE_MODEL_SPEC` 选择 `provider_id:model_id` |
| MCP 工具 | 为 LeaderAgent 选择有 `ndvi` 和 `statistics` 的公共服务。使用 `--mcp` 指定实际服务前缀，例中为 `earth`。NDVI 需支持 `profile=earth_bench_v2` |
| 样本 | 用 `--data` 指向第 125 题目录，内含 8 月 1 至 30 日的 60 个 TIFF 文件。只将原始波段上传到会话，参考数值由测试客户端单独计算 |

此测试以 `--isolated` 确认使用隔离环境。每轮显式开启 `always_trust`，仅给测试用户开放必要的工具，避免挂载业务文件、生产服务或个人凭据。调用外部聊天模型会产生用量。先用单日检查连接。

```bash
uv run --no-sync python -m test.e2e.earth_bench --isolated \
  --email bench@example.org --model-spec deepseek:deepseek-flash \
  --data /path/to/question125 --mcp earth --days 1 \
  --report save/bench/earth-one.json
```

将 `--days 1` 改为 `--days 30`，改用独立报告路径。默认 `--batch 5`，共六批，每天先计算 NDVI，再对输出文件统计大于 0.3 的有效像元比例。第七轮仅依靠历史消息回答峰值日期、均值、早期覆盖率与首轮随机验收码。也可使用 `--batch 30` 测试单轮连续调用。

脚本在第一轮重放同一幂等请求，使用 `Last-Event-ID` 恢复一次中断的 SSE，检查持久化消息与工具参数，下载每份报告及 TIFF 做逐像元比较。报告按轮给出接收到首事件、首工具、首文本、最终完成的耗时，以及服务端返回的用量。检查 `usage.available` 与 `usage.complete` 判断用量是否完整。失败时检查报告中的轮次和运行 ID。报告保留在客户端，消息与产物保留在测试账号。

[本地回放替身](../../test/support/earth_replay.py)只用于验证工具链，按已有会话历史返回固定的下一步调用，不代表真实模型的自主执行能力。真实测试直接通过应用已启用的供应商运行。
