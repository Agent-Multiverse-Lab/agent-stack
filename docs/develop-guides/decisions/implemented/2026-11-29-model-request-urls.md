# Embedding 与 Rerank 使用完整请求地址

状态：implemented
类型：simplification
Owner：模型供应商 HTTP 输入与运行时适配器

## 问题

模型供应商的 [HTTP 模型](../../../../backend/api/router/models/schemas.py) 和[路由](../../../../backend/api/router/models/providers.py) 提供按能力区分的地址字段。
内部构造器另外接受 `endpoint`，并从 `base_url` 推导请求路径，造成配置值与请求地址含义不同。
适配器只接收一个完整请求地址，直接发送请求。

## 决策

- Embedding / Rerank 构造器与工厂统一只接收 `base_url`，原样用于 HTTP 请求。
- 移除 `endpoint` 参数、Embedding 路径推导以及 Rerank 路径补全。
- 保留供应商按能力配置的字段和加载器已有的地址选择顺序；选中值必须是完整请求地址。
- Rerank 已有的 DashScope 环境变量地址用于能力地址为空时的选择，适配器不再接收第二个地址参数。
- Gemini 原生批量接口仍按完整 URL 选择请求与响应格式；这一步不改写 URL。
- 新建供应商预设使用完整请求地址，已有数据库记录保持原值，不自动迁移或补路径。
- Gemini 预设使用[官方 OpenAI 兼容 Embeddings 接口](https://aistudio.google.com/docs/openai#embeddings)，让两个预置模型共用固定 URL。
- Chat 根据供应商协议分流：Anthropic / Gemini 专用，其余默认 OpenAI compatible；模型名称不参与判断。

## 替代方案

保留基础地址与完整地址两个入口会继续要求调用方区分两种含义。
自动识别地址前缀并补路径会使保存值与实际请求地址不一致。

## 后果

已有配置中的服务前缀需要由配置维护者改为完整请求 URL；启动时的预置补齐不会修改这些记录。
能力地址为空时继承的供应商地址也按完整请求 URL 使用。现有业务数据库记录不自动迁移。

## 验证

- 自定义完整路径、尾斜线及查询参数在同步与异步请求中保持原样。
- OpenAI 兼容和 Gemini 原生 Embedding 请求格式保持正确。
- Rerank 工厂与加载器传递一个完整 URL，不追加路径。
- 预设为缺失供应商填入完整 URL，保留已有供应商配置。
- Chat 专用分支与默认分支、模型目录和自定义模型加载均通过聚焦测试。

验证入口：[运行时与加载器](../../../../test/integration/model/test_model_runtime.py)、[Rerank 请求](../../../../test/integration/knowledge/test_reranker.py)、[预置与持久配置](../../../../test/integration/model/test_model_provider_presets.py)、[Chat 目录](../../../../test/integration/model/test_model_cache.py)。
