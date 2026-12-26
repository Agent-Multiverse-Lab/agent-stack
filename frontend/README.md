# AM Web

React frontend for AM (Agent Multiverse). The current Chat flow uses the FastAPI authentication,
Thread, Agent Run, cancellation, and SSE endpoints through the Vite `/api` proxy.
The web app targets desktop browsers and uses desktop layouts throughout.

## Technology stack

- React, TypeScript, Vite, React Router, and React Context.
- All shared UI and interactive primitives use shadcn/ui components based on Base UI, with Tailwind CSS v4 and Lucide icons.
- Browser `fetch` for API and SSE communication; Vite proxies `/api` to FastAPI during development.
- npm, TypeScript, ESLint, and Vitest for development and validation.

## Commands

```bash
npm install
npm run dev
npm run typecheck
npm run lint
npm run test:lint
npm test
npm run build
npm run preview
```

## Frontend conventions

Development rules live in [`frontend/AGENTS.md`](AGENTS.md); directory ownership, naming, component selection,
styling, theme tokens, and validation requirements are documented in
[`docs/develop-guides/design.md`](../docs/develop-guides/design.md).
