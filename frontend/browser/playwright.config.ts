import { defineConfig } from "@playwright/test";

const baseURL = "http://127.0.0.1:4183";
const apiURL = process.env.npm_lifecycle_event === "test:browser:api"
  ? process.env.BROWSER_TEST_API_URL
  : undefined;
const systemKeys = new Set([
  "PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TMP", "TEMP", "SystemRoot", "USERPROFILE", "LOCALAPPDATA",
]);
const systemEnv = Object.fromEntries(Object.entries(process.env).filter(([key]) => systemKeys.has(key)));
// webServer.env 会与宿主变量合并。清空其余值，避免把业务凭据传给 Vite。
const clearedEnv = Object.fromEntries(Object.keys(process.env)
  .filter(key => !systemKeys.has(key))
  .map(key => [key, ""]));

export default defineConfig({
  testMatch: "*.pw.ts",
  outputDir: "../test-results",
  workers: 1,
  forbidOnly: true,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  use: {
    baseURL,
    launchOptions: { env: systemEnv },
    locale: "en-US",
    viewport: { width: 1440, height: 900 },
    reducedMotion: "reduce",
  },
  webServer: {
    cwd: "..",
    env: { ...clearedEnv, BROWSER_TEST_API_URL: apiURL ?? "" },
    // 完成构建后再开放端口，避免首屏加载时开发服务器重新优化依赖。
    command: "vite build --config browser/vite.config.ts && vite preview --config browser/vite.config.ts --host 127.0.0.1 --port 4183 --strictPort",
    timeout: 120_000,
    url: baseURL,
    reuseExistingServer: false,
  },
});
