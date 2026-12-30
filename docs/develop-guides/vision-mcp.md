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

## Agent 执行评测

[Agent Eval](../../test/e2e/agent_eval.py) 用 RGB 题目检查会话、文件上传、输入幂等、工具调用、SSE 断线恢复和历史记录。原题逐图核对 `call_image_mcp` 使用的工作区路径。改编题从空附件开始，按每个位置核对查询、取图和指定模型的调用关系。即使 Agent 最终给出答案，发生过的工具错误仍会计入失败。识别结果、答案内容和格式均不参与判定。

将 `BENCH_ROOT` 指向独立的 vision-mcp 数据目录，按该项目的 `bench/retrieval/README.md` 生成题单。下列命令在 Agent Stack 根目录执行。先用 `--plan` 离线核对题单、原图和检索样图的摘要，无需令牌和运行中的服务。`image_tool_limit_cases` 列出超过图片工具限制的题目，原图保持不变。

```bash
uv run --no-sync python -m test.e2e.agent_eval --data-root "$BENCH_ROOT" --suite all --plan
```

真实评测使用隔离的 API、Worker、测试用户和支持工具调用的聊天模型。设置 `AGENT_STACK_SMOKE_BASE_URL`、`AGENT_STACK_SMOKE_TOKEN` 和 `AGENT_STACK_SMOKE_MODEL_SPEC`（`provider_id:model_id`）。默认角色为 `LeaderAgent`，可用 `--agent` 指定。原题需挂载图片工具和公共视觉 MCP。检索题还需独立的影像检索 MCP，与评测客户端共享报告目录。通过 `--mcp` 或 `AGENT_EVAL_MCP` 指定其注册名。

使用临时源码目录时，在启动 API、Worker 和评测客户端前分别设置 `AGENT_STACK_LOG_DIR`，指向临时目录以外的专用持久路径，例如 `"$BENCH_ROOT/reports/retrieval/logs"`。容器部署挂载对应的日志目录。评测客户端在[业务日志](development.md#业务日志)写入 `agent.eval`，按 `attempt` 找到 `run_id` 后可在 Worker 日志中定位具体工具。清理环境前确认各进程的日志已保留。

`--isolated` 会创建真实会话并显式设置 `always_trust`。仅为测试用户开放本轮所需工具，避免挂载个人数据或生产凭据。模型与影像服务会接收相应输入并产生用量。用 `--limit` 限制题目数，`--repeat` 重复选中的题目，每次创建独立会话。

```bash
uv run --no-sync python -m test.e2e.agent_eval --data-root "$BENCH_ROOT" --isolated --suite original --limit 1
uv run --no-sync python -m test.e2e.agent_eval --data-root "$BENCH_ROOT" --isolated --case bj-green --mcp bench-imagery
uv run --no-sync python -m test.e2e.agent_eval --data-root "$BENCH_ROOT" --isolated --retry "$BATCH_ID" --mcp bench-imagery
```

在 `$BENCH_ROOT/reports/retrieval` 中排查失败。任一条目失败或阻塞时，批次命令返回非零退出码。`--retry` 只选取原批次中未通过或未完成的记录，核对题目和输入摘要后新建批次，保留原始证据。

| 入口 | 用途 |
| --- | --- |
| `batches/<batch_id>/summary.json` | 查看完成数、首个错误分布、调用次数、P50 和 P95 耗时，按 `attempt` 定位单题 |
| `attempts/<attempt>/report.json` | 从 `first_failure` 和 `issues` 找到出错步骤，对照 `calls` 检查工具、输入和耗时。环境或数据源问题单独标记为 `blocked` |
| `attempts/<attempt>/agent.jsonl` | 按 `run_id`、`turn_id`、`tool_call_id` 对照 SSE 和历史。检索题用本地 `trace_id` 关联同目录的 `calls.jsonl` |

创建 Run 后，报告中的 `langfuse_lookup.session_id` 对应会话 ID，`langfuse_lookup.metadata.s2c_run_id` 对应业务 Run ID。这些字段供查询使用，无法证明上报成功。实际追踪取决于 Worker 的 [Langfuse 回调配置](../../backend/infrastructure/observability/langfuse.py)。启用前确认追踪端点允许接收模型输入与工具数据。详见[评测决策](decisions/implemented/2026-12-29-agent-execution-eval.md)。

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
