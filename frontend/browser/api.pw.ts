import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";

test("a fresh account can rename a session and reload its saved title", async ({ page, request }) => {
  if (!process.env.BROWSER_TEST_API_URL) throw new Error("Run with the temporary api_url fixture");
  await page.addInitScript(() => localStorage.setItem("am-language", "en"));
  await page.goto("/login");
  await page.getByRole("button", { name: "Create one" }).click();
  const password = randomUUID();
  await page.getByLabel("Email", { exact: true }).fill(randomUUID() + "@example.com");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Ensure your password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Create Account", exact: true }).click();
  await expect(page.getByText("Account created successfully. Please log in.")).toBeVisible();
  const login = page.waitForResponse("**/api/auth/login");
  await page.getByRole("button", { name: "Sign In", exact: true }).click();
  const { access_token, user } = await (await login).json();
  expect(user.is_admin).toBe(false);
  await expect(page).toHaveURL("/");

  // 创建空会话，不经过模型供应商。令牌只保留在本用例的浏览器上下文。
  const response = await request.post("/api/v1/agents/sessions", {
    headers: { Authorization: "Bearer " + access_token, "Idempotency-Key": randomUUID() },
    data: { agent_id: "LeaderAgent", title: "Untitled research" },
  });
  await expect(response).toBeOK();
  const { thread_id } = await response.json();
  await page.goto("/c/" + thread_id);
  const title = page.getByRole("heading").getByRole("button", { name: "Untitled research" });
  await title.click();
  const editor = page.getByRole("textbox", { name: "Session title" });
  await editor.fill("Browser research");
  const saved = page.waitForResponse(res =>
    res.request().method() === "POST" && res.url().endsWith("/sessions/" + thread_id));
  await editor.press("Enter");
  expect((await saved).ok()).toBeTruthy();
  await page.reload();
  await expect(page.getByRole("heading").getByText("Browser research")).toBeVisible();
  await expect(title).toHaveCount(0);
});
