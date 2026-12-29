# 本人回答反馈与管理员读取范围

状态：implemented
类型：feature
Owner：会话 API、聊天消息、管理员设置

## 问题

聊天页可同时展示过程文字、工具结果和最终回答。按展示顺序猜测回答会让反馈关联到中断的执行段。管理员需要查看用户主动提交的评价，用户需要在提交前确认分享范围。

## 决策

- [会话路由](../../../../backend/api/router/public_v1/agents/turns.py)先校验本人对目标会话的访问权，包括子会话的有效关系。管理员没有代评权限。
- [回答查询](../../../../backend/services/agent_service/repositories/answer_feedback.py)校验会话、Run 所属用户与轮次，要求已完成的轮次指向本次执行，输出指针指向该执行的普通助手消息。历史按页批量读取可评状态和已有反馈。缺少明确结果指针的历史回答不开放评价。
- [反馈弹窗](../../../../frontend/src/pages/chat/components/messages/AnswerFeedbackControl.tsx)在提交前说明管理员可见范围。点击赞踩只打开弹窗。用户确认后才发送评分和说明，预设原因合并进说明，合计最多 2000 字。
- 每条消息最多一份反馈。写入与撤销在会话锁内完成。重复 PUT 更新现值，DELETE 删除记录，重复撤销仍成功。修改反馈不改变会话排序，也不写进模型上下文。
- [管理员接口](../../../../backend/api/router/agents/management.py)复用管理员依赖，按首次提交的独立序号倒序翻页。每项仅包含评分和说明。[设置列表](../../../../frontend/src/layouts/MainLayout/components/SettingsFeedback.tsx)按纯文本显示，可以筛选、刷新和加载更多。

## 替代方案

把评价写进消息元数据会扩大模型输入与审计的读取范围。为反馈复制消息、用户资料或提供追踪链接会把分享范围扩大到用户没有主动提交的信息。独立表只引用消息主键，汇总时校验有效记录。

## 后果

已有库先应用[迁移 0060](../../../../migrate/versions/0060_answer_feedback.py)，无需回填。会话归档后该会话的评价退出汇总，物理删除消息时级联删除评价。回退迁移会删除全部反馈并保留原消息。用户自行填入说明的内容会完整显示给管理员。

## 验证

- [HTTP 与 SQLite](../../../../test/integration/agent/test_turn_resources.py)覆盖归属冲突、身份隔离、改评撤销、分页和管理员响应字段。[迁移测试](../../../../test/integration/agent/test_answer_feedback_migration.py)覆盖升级、级联和回退。
- [消息交互](../../../../frontend/src/pages/chat/components/messages/AnswerFeedbackControl.test.tsx)验证确认时机、回显和失败草稿。[管理员列表](../../../../frontend/src/layouts/MainLayout/components/SettingsFeedback.test.tsx)验证纯文本、筛选、分页和迟到响应。
