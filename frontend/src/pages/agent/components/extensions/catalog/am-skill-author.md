---
name: am-skill-author
description: Draft a reusable SKILL.md with a clear trigger, steps and acceptance checks.
metadata:
  version: "1.0"
---

# 编写可复用的 SKILL.md

1. 根据用户提供的任务样例，确定何时使用技能、必要输入、可用工具、授权边界和预期交付物。只保留跨任务稳定的操作步骤。
2. 选择 1 至 64 个字符的小写英文字母与数字组成的标识，单词间以单个连字符分隔。描述应写出适用场景和预期结果。
3. 输出 UTF-8 Markdown 草稿。首行和 YAML 头结束行各写三个连字符；头部包含 name 和 description，版本号可写在 metadata.version。结束行后必须有正文。
4. 正文按输入核对、执行、异常处理、结果检查排列。只依赖当前部署实际提供的能力，不嵌入密钥或提升权限的指令。
5. 给出一个应该触发的任务、一个不应触发的相邻任务和一次缺少输入的处理示例。使用用户要求的语言，不自动安装或发布。
