# 本地知识库的检索配置、原文引用与图谱证据

状态：implemented

类型：feature

Owner：Knowledge、Task Worker、Web

## 问题

分块浏览、检索测试、问答、评估和 Agent 需要对同一份资料给出相同的文件身份。正文修改或重切后，复用的分块序号可能指向另一段文字。旧集合也可能只有稠密向量，或已建 BM25 索引但未启用文本匹配。

## 决策

沿用[发布与读取边界](2026-12-14-knowledge-publication.md)，配置更新规则由本文修订。保留个人库、React 工作区、Milvus 2.6 和现有发布指针。

- Web 建库从启用目录选择嵌入模型。服务端校验后在库设置内锁定模型，首次入库确定维度。兼容未提交模型的老客户端，沿用首次索引时绑定的规则。
- [配置服务](../../../../backend/services/knowledge_service/workspace.py)在库行锁内按提交字段合并 JSON，保存配置修订和创建时的模型约束。新客户端带上次读到的配置修订，过期返回 409。旧客户端缺省字段保留，显式提交的字段仍按后写优先处理。
- [检索用例](../../../../backend/services/knowledge_service/operations.py)核对当前库与指定文件，测试覆盖只作用于单次请求。问答、评估和 Agent 复用同一召回路径。会话选择和账号状态仍由 Agent 入口逐次复查。
- [Milvus 存储](../../../../backend/services/knowledge_service/store/milvus/milvus.py)为新集合开启中文分析和文本匹配。旧集合只读探测，BM25 或文本条件不可用时给出明确错误。[工作台](2026-12-21-knowledge-workbench.md)可开启图谱融合检索。关闭图谱时纯关键词跳过查询嵌入，最低相似度仅约束向量检索。混合检索两路使用同一过滤表达式，通过 WeightedRanker 合并，发布校验先于重排。
- [入库分块](../../../../backend/services/knowledge_service/flow/index_markdown.py)按 Markdown 源位置记录从 1 开始的行段。空行计入偏移，补入的标题路径不扩张正文范围。分块在代次内按连续序号分页。命中、问答引用与图谱新证据携带修订和代次，旧分块保留空行号。
- [阅读器](../../../../frontend/src/components/common/DocumentReader.tsx)每次打开都重新请求有权限的正文。修订或代次变化时阻止错位显示。关闭侧栏保留当前查询。编辑与重新解析沿用服务端已有状态限制。Markdown 保存冲突保留编辑框文本。
- 图谱抽取按同一已发布代次逐页读分块，每块调用抽取模型，单文件内去重时保留首条来源。文件级任务成功后图谱可见。旧图谱可从文件入口阅读。逐块重试、多来源归并和排名融合见[后续设计](../proposed/2026-12-21-knowledge-graph.md)。

## 工作区交互

[知识库详情](../../../../frontend/src/pages/knowledge/KnowledgeBaseDetailPage.tsx)沿用七个页签。顶部配置管理整库默认值，文档列表承担日常处理。模型停用后文档页提示原因，保留解析、阅读和下载。

| 入口 | 用户操作 | 返回路径与失败处理 |
| --- | --- | --- |
| 文档 | 按文件夹和状态筛选，上传文件或目录，在右侧核对原件和 Markdown | 解析完成后显式入库。图谱失败时保留入库状态和独立重试入口 |
| 分块 | 按序号分页，检查标题与内容 | 有行号时定位原文，没有行号时打开文件 |
| 搜索 | 调整文本条件、混合权重和文件范围 | 只对本次检索生效。打开出处时保留结果与筛选 |
| 知识图谱 | 选中实体，高亮一到三跳，查看有向关系 | 来源与当前发布版本一致时提供行段。旧图仍可从文件进入 |
| 知识问答 | 阅读答案，核对编号对应的引用 | 关闭阅读侧栏后保留对话，过期引用提示重新检索 |
| 评估 | 导入样本，按 K 比较检索结果 | 沿用任务报告，检查逐题命中与遗漏 |
| 任务 | 区分成功、失败、未处理和取消请求 | 查看逐项错误，按现有任务契约重试解析 |

## 替代方案

整体升级 Milvus 并清库会破坏既有绑定和引用。对向量命中再按关键词排序会漏掉只被 BM25 召回的资料。按相同字符串首次出现位置回查，在重复段落和标题补全时会高亮错误位置。

## 后果

新库无须迁移 PostgreSQL 表。已有文件需在后续入库时才获得精确行号，单独修改检索策略不回填历史记录。Milvus 2.6 的高亮为已命中正文内的字面匹配，分词命中可能没有可标记的连续文字。重排分单列。图谱逐块调用增加长文成本，抽取失败仍按文件重试。

Milvus 2.6.4 关闭嵌入式 etcd 客户端时可能因 `context canceled` 触发 panic。
[临时存储测试](../../../../test/support/compose.milvus.yml)单独启动 etcd，等 Milvus 退出后再停止它。
测试用 Milvus 容器将 core 文件大小限制为零，避免转储占满宿主机分区。
持久化服务沿用原有配置，保留元数据和崩溃诊断能力。

## 验证

- [检索单测](../../../../test/unit/knowledge/test_knowledge_retrieval.py)覆盖权重、零分、最低相似度和高亮。[分块定位](../../../../test/unit/knowledge/test_chunk_source_lines.py)覆盖空行和重复段落。[存储集成测试](../../../../test/integration/services/test_knowledge_storage.py)使用 Milvus 和 Neo4j 验证文件范围、旧集合和已发布版本，运行方式见[开发指南](../../development.md)。
- [图谱抽取单测](../../../../test/unit/knowledge/test_knowledge_extractor.py)验证 JSON 解析和首次证据保留。[工作区测试](../../../../test/integration/knowledge/test_knowledge_workspace.py)检查执行前的文件状态。[存储集成测试](../../../../test/integration/services/test_knowledge_storage.py)验证模型结构化输出和 JSON 回退、旧索引跨页读取、失败后文本可检索、重复抽取清理和实体复用。
- [PostgreSQL 回归](../../../../test/integration/services/test_knowledge_publication.py)覆盖绑定、配置冲突、发布、权限撤销与清理。
- [Web 测试](../../../../frontend/src/pages/knowledge/KnowledgeBaseDetailPage.test.tsx)覆盖查询返回、过期引用、正文草稿和关系入口。
