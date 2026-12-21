# 知识库工作台的导入、发布和共享

状态：implemented

类型：architecture

Owner：Knowledge、Task Worker、PostgreSQL

## 问题

仅靠向量集合难以复查分块原文和图谱证据。重放目录上传也需要稳定回执。
知识库共享要求区分能看到库、能读管理后台和能改库的账号。

## 决策

以 [Yuxi v0.8.0](https://github.com/xerrors/Yuxi/tree/0fa68b050af3ce3d605e5abad7bfc123f0158169/backend/yuxi/modules/knowledge)
为业务基准。分块、文档解析、连接器、共享规范化、图谱抽取、检索参数、阅读、评估及分块测试
复用或改写该版本代码，保留 [MIT 许可](../../../../backend/knowledge/YUXI-LICENSE)。
个人库接口和会话选择边界沿用[文档发布规则](2026-12-14-knowledge-publication.md)。

| 能力 | 正式版入口 | 本地实现及约束 |
| --- | --- | --- |
| 权限 | manager、identity/permissions | [权限判定](../../../../backend/knowledge/access.py)从有效登录 UID 查询知识域角色与部门。v2 显式指定全局、部门或用户，管理范围是读取范围的子集。操作者并入对应读取范围。普通成员最多只读，管理员按范围管理，超级管理员可管理全部库。 |
| 库与目录 | services/administration、directories | [管理接口](../../../../backend/api/router/knowledge_management.py)区分工作台与成员可见列表。目录和文件共享名称空间。工作台递归删除整棵子树，同事务登记外部回收。个人入口只删空目录。 |
| 导入 | services/uploads、imports | [暂存与登记](../../../../backend/knowledge/imports.py)用随机标识代替对象 URL，按操作者及可选库绑定。领取时检查目标库管理权、摘要和路径。七天后回收未领取对象。相同导入标识与请求指纹返回原回执，异参冲突。 |
| 解析与阅读 | documents、services/document_resets | 原件保留。解析、编辑及重置在租约和正文修订检查后发布。附件使用修订专属前缀。阅读、查找和引用保留行号、字符范围、修订和代次。 |
| 分块与检索 | chunking、implementations/milvus | [入库与检索](../../../../backend/service/knowledge_service.py)按库、文件和请求合并六种预设。先写 PostgreSQL 分块，向量写入最多三次，再发布代次。命中回读业务库正文。向量、BM25、混合召回和重排沿用[检索规则](2026-12-21-knowledge-retrieval.md)。 |
| 图谱 | graphs、services/graph_build | [图谱构建](../../../../backend/knowledge/graph/build.py)锁定抽取器类型，模型及 Schema 可更新。按块存结果和失败原因。构建、向量修复、单文件清图共用队列与代次检查。查询按规范实体名和类型合并，使用个性化 PageRank 和加权 RRF。 |
| 评估 | evaluation | [评估任务](../../../../backend/knowledge/evaluation/jobs.py)复用任务租约。JSONL 上传或向量／图谱增强生成题目，按题记录结果，输出召回、F1 和可选模型判分。 |
| 外部知识源 | implementations/dify、feishu、notion | [类型列表和新建接口](../../../../backend/service/knowledge_catalog.py)仅开放 Milvus 和飞书。[只读连接器](../../../../backend/knowledge/connectors/__init__.py)保留已有 Dify、Notion 库的访问能力，避免关闭新建入口影响存量查询。飞书可按空间读取文档。 |

## 替代方案

替换整套身份与调度系统会扩大到会话执行。仅用向量库保存证据会让业务查询依赖外部索引可用性。
工作台复用现有模型目录、任务队列和存储适配，承担新旧代次并存与派生记录回收成本。

## 后果

- [迁移 0045](../../../../migrate/versions/0045_knowledge_workbench.py)增量建表，保留原件、修订和模型绑定。
  旧集合继续读取，重新入库才生成业务分块。降级检测到新记录或文件处理参数时拒绝丢弃数据。
- 无身份记录按普通用户处理。个人库仍由本人管理。新库缺省私有，全局共享须显式设置。
  受管库所有者失去管理员角色后，个人库路由也不能继续管理该库。
- PostgreSQL 用分块 JSON 保存抽取证据，Neo4j 按文件代次投影。图查询受节点预算限制。
  库级清图在无活动任务时同步执行。旧集合的文本高亮采用字面匹配。
- 解析自动入库保留已解析文件列表。删除或重置使旧代次失效，清理失败由独立任务进程重试。
  共享管理员在库内查询、取消和重试解析任务，每次复核管理权。个人任务中心保留所有者限制。
  库外暂存的原件在删除文件或库时单独回收。

工作台公开四个独立的解析及入库动作。图片路径仅解析当前文件的资源标识。正式版的导出路由返回 501，工作台沿用该答复。

## 验证

运行[工作台回归和故障定位](../../development.md#知识库工作台验证)。
关键用例覆盖跨部门撤权、同一清单并发登记、租约过期、清图重建、评估恢复和带数据回退保护。
