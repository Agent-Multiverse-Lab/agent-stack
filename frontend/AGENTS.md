# Web 开发约定

本目录是 React/TypeScript 前端，界面产品名为 `AM`（Agent Multiverse）。遵循根 [AGENTS.md](../AGENTS.md)，目录职责、视觉和交互取舍见[设计规范](../docs/develop-guides/design.md)。

- 按实际所有权组织代码：页面专用内容留在 `pages/<feature>/`，跨页面产品组件放在 `components/common/`；需要共享时再提取。
- 优先组合已有 UI 组件，保持同类操作、主题、加载与错误状态的一致性。权限行为需核对后端契约。
- 静态规则由 [ESLint 配置](eslint.config.js) 和 [规则实现](lint/repository-rules.js) 检查；交互变化仍需验证真实页面行为。

在 `frontend/` 运行 `npm run lint`、`npm run test:lint`、`npm test` 和 `npm run build`；构建包含 TypeScript 检查。开发启动见 [README.md](README.md)。
