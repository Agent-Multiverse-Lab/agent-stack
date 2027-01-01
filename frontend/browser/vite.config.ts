import { defineConfig } from "vite";
import app from "../vite.config";

const target = process.env.BROWSER_TEST_API_URL;
if (target) {
  const port = Number(/^http:\/\/127\.0\.0\.1:([1-9]\d{3,4})$/.exec(target)?.[1]);
  if (!Number.isInteger(port) || port < 1024 || port > 65535 || port === 5050 || port === 4183) {
    throw new Error("Expected a temporary loopback BROWSER_TEST_API_URL from the isolated API fixture");
  }
}

// 完全替换开发代理。模拟用例即使漏掉拦截也不会把请求发给业务服务。
const proxy = target ? { "/api": { target, changeOrigin: true } } : undefined;

export default defineConfig({
  ...app,
  envDir: false,
  envPrefix: [],
  build: { outDir: "node_modules/.cache/agent-stack-playwright" },
  server: { proxy },
  preview: { proxy },
});
