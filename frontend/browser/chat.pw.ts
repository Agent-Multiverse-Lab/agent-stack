import { expect, test, type Page, type Route } from "@playwright/test";

const sessions = "/api/v1/agents/sessions";
const events = sessions + "/root/events";
const model = "local:chat";
const now = "2026-01-01T00:00:00Z";
const run = { run_id: "run", turn_id: "turn", run_type: "chat", status: "running", started_at: now };
const root = {
  title: "Research", thread_id: "root", agent_id: "LeaderAgent", metadata: {}, config_snapshot: { model_spec: model },
  project_id: null, pinned: false, created_at: now, updated_at: now,
};
const child = { ...root, title: "Review", thread_id: "review" };
const draft = {
  file_id: "file-1", file_name: "notes.txt", content_type: "text/plain", file_size: 5,
  bucket_name: "attachments", object_name: "notes.txt", access_url: "/api/v1/agents/files/file-1/download",
};

function message(message_id: number, role: string, content: string) {
  return { message_id, role, content, status: "completed", message_type: "text", attachments: [],
    run: { ...run, status: "completed" }, created_at: now, updated_at: now };
}

function gate() {
  let release!: () => void;
  const ready = new Promise<void>(resolve => { release = resolve; });
  return { release, ready };
}

function finish(route: Route, run_id: string, status: "completed" | "cancelled") {
  const type = "agent.session.turn." + status;
  const data = { type, status, run_id, thread_id: "root", scope: "agent_run", created_at: now };
  return route.fulfill({
    contentType: "text/event-stream",
    body: "id: 1\nevent: " + type + "\ndata: " + JSON.stringify(data) + "\n\n",
  });
}

async function openChat(page: Page, detail: () => object, members = [root]) {
  page.on("pageerror", error => { throw error; });
  await page.addInitScript(() => {
    localStorage.setItem("au.access_token", "test-browser");
    localStorage.setItem("am-language", "en");
  });
  const tree = members.map(thread => ({
    ...thread, name: thread.title, path: thread === root ? "/root" : "/root/review",
    parent_thread_id: thread === root ? null : "root", status: "completed", pending_interaction: null,
  }));
  const responses: Record<string, unknown> = {
    "/api/auth/me": { uid: "owner", email: "browser@example.com", is_active: true, is_admin: false },
    "/api/models": { data: { local: { provider_id: "local", display_name: "Local",
      models: [{ category: "chat", model_id: "chat", capabilities: [] }] } } },
    "/api/projects": [],
    "/api/tasks/summary": { status_counts: {} },
    "/api/agent/LeaderAgent": { summary_threshold: 32000 },
    "/api/sandbox/workspace": { items: [], path: "/workspace" },
    "/api/knowledge/bases": [],
    "/api/skills/accessible": [],
    "/api/v1/agents/": [{ id: "LeaderAgent", name: "Leader", description: "" }],
    [sessions]: { items: [root], next_cursor: null },
    [sessions + "/root/cooperation"]: { root_thread_id: "root", sessions: tree, stopped: false },
    [sessions + "/review"]: { thread: child, messages: [message(1, "assistant", "Member response")] },
  };
  // 保留每条用例自己的指令和 SSE 路由，未声明的请求不允许进入开发服务。
  await page.route("/api/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === events || path === "/api/v1/agents/files") return route.fallback();
    if (request.method() === "GET") {
      if (path === sessions + "/root") return route.fulfill({ json: { thread: root, ...detail() } });
      if (path in responses) return route.fulfill({ json: responses[path] });
    }
    throw new Error("Unexpected request: " + request.method() + " " + path);
  });
  // 审批对话框会隐藏背景会话标题，各场景分别等待首个可交互的页面元素。
  await page.goto("/c/root");
}

test("upload and send once, stop the correct turn, then restore history", async ({ page }) => {
  const commands: object[] = [];
  const initial = message(1, "user", "Start here");
  const submitted = { ...message(2, "user", "Read my notes"), attachments: [{ ...draft, available: true }] };
  const cancelled = gate();
  await page.route("**/api/v1/agents/files", route => {
    expect(route.request().postDataBuffer()?.toString()).toContain('filename="notes.txt"');
    expect(route.request().postDataBuffer()?.toString()).toContain("hello");
    return route.fulfill({ json: [draft] });
  });
  await page.route("**" + events + "**", async route => {
    const request = route.request();
    if (request.method() === "GET") {
      expect(new URL(request.url()).searchParams.get("run_id")).toBe("run");
      await cancelled.ready;
      return finish(route, "run", "cancelled");
    }
    expect(request.headers()["idempotency-key"]).toBeTruthy();
    const [command] = request.postDataJSON().events;
    commands.push(command);
    if (command.type === "agent.session.input.cancel") cancelled.release();
    return route.fulfill({ json: {
      ...run, thread_id: "root", stream_url: events + "?run_id=run",
      status: commands.length === 1 ? "pending" : "cancel_requested",
    } });
  });
  await openChat(page, () => ({
    messages: commands.length ? [initial, submitted] : [initial],
    active_run: commands.length === 1 ? run : null,
  }));
  await expect(page.getByText(initial.content, { exact: true })).toBeVisible();
  const composer = page.getByRole("form", { name: "Agent message composer" });
  await composer.locator('input[type=file]').setInputFiles({
    name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("hello"),
  });
  await expect(composer.getByText("notes.txt")).toBeVisible();
  await composer.getByRole("textbox").fill("Read my notes");
  const subscribed = page.waitForRequest("**" + events + "?run_id=run");
  await composer.getByRole("button", { name: "Send message" }).click();
  await subscribed;
  await composer.getByRole("button", { name: "Cancel response" }).click();
  await expect(composer.getByRole("button", { name: "Cancel response" })).toHaveCount(0);
  expect(commands).toMatchObject([
    { type: "agent.session.input.message", input: [{ content: [{ text: "Read my notes" }] }],
      options: { attachment_file_ids: ["file-1"], model } },
    { type: "agent.session.input.cancel", turn_id: "turn", expected_run_id: "run" },
  ]);
  await page.reload();
  await expect(page.getByText("Read my notes", { exact: true })).toBeVisible();
  await expect(page.getByText("notes.txt")).toBeVisible();
  await expect(composer.getByRole("button", { name: "Send message" })).toBeVisible();
  expect(commands).toHaveLength(2);
});

test("SSE reconnects with the last event ID and appends each delta once", async ({ page }) => {
  const next = gate();
  const done = gate();
  const cursors: (string | undefined)[] = [];
  await page.route("**" + events + "**", async route => {
    const cursor = route.request().headers()["last-event-id"];
    cursors.push(cursor);
    if (cursor === "12") {
      await done.ready;
      return finish(route, "run", "completed");
    }
    if (cursor) await next.ready;
    const event = {
      type: "agent.session.turn.output_text.delta", scope: "agent_run", run_id: "run",
      thread_id: "root", message_id: "reply", delta: cursor ? " beta" : "Alpha", created_at: now,
    };
    // 模拟两个没有终态的断开，重连前详情只给出活跃状态，不提供文本。
    return route.fulfill({
      contentType: "text/event-stream",
      body: "id: " + (cursor ? "12" : "11") + "\ndata: " + JSON.stringify(event) + "\n\n",
    });
  });
  await openChat(page, () => cursors.length < 3
    ? { active_run: run, messages: [] }
    : { active_run: null, messages: [message(1, "assistant", "Alpha beta")] });
  await expect(page.getByText("Alpha", { exact: true })).toBeVisible();
  next.release();
  await expect(page.getByText("Alpha beta", { exact: true })).toBeVisible();
  done.release();
  await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();
  expect(cursors).toEqual([undefined, "11", "12"]);
});

test("rejecting an approval resumes exactly its saved waitpoint", async ({ page }) => {
  const commands: object[] = [];
  const pending = {
    thread: { ...root, current_turn: {
      id: "turn", status: "requires_action", current_run_id: "run", current_run: { ...run, status: "interrupted" },
      waitpoint: { id: "decision", kind: "human", run_id: "run" }, started_at: now,
    } },
    pending_interaction: {
      name: "tool_approval", created_by_run_id: "run",
      questions: [{ question_id: "write", tool_name: "write_file", question: '{"file_path":"/workspace/test.txt"}',
        options: [{ label: "批准", value: "approve" }, { label: "拒绝", value: "reject" }] }],
    },
    messages: [],
  };
  await page.route("**" + events + "**", route => {
    if (route.request().method() === "GET") return finish(route, "after-review", "completed");
    commands.push(...route.request().postDataJSON().events);
    return route.fulfill({ json: { ...run, run_id: "after-review", run_type: "resume",
      thread_id: "root", status: "pending", stream_url: events + "?run_id=after-review" } });
  });
  await openChat(page, () => commands.length
    ? { messages: [message(1, "assistant", "Write declined")] }
    : pending);
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText(/test\.txt/)).toBeVisible();
  await dialog.getByRole("button", { name: "Reject" }).click();
  expect(commands).toEqual([]);
  await dialog.getByRole("button", { name: /Submit decisions/ }).click();
  await expect(page.getByText("Write declined")).toBeVisible();
  expect(commands).toEqual([{
    type: "agent.session.input.resume", expected_run_id: "run", turn_id: "turn", waitpoint_id: "decision",
    response: { type: "answer", answers: { write: "reject" } },
  }]);
});

test("reveals the matching evidence and follows its numbered reference", async ({ page }) => {
  const result = { title: "Evidence", url: "https://example.org/notes", content: "An exact sentence from the source." };
  const tool = { ...message(1, "assistant", ""), tool_calls: [
    { name: "web_search", tool_call_id: "search", args: {}, output: { results: [result] }, status: "completed" },
  ] };
  await openChat(page, () => ({ messages: [tool, message(2, "assistant", result.content)] }));
  await page.getByRole("button", { name: "Show answer sources" }).click();
  const marker = page.getByRole("link", { name: "1. Evidence" });
  const source = page.getByRole("link", { name: /Evidence · example.org/ });
  await expect(source).toHaveAttribute("href", result.url);
  await marker.click();
  await expect(source).toBeInViewport();
  await expect(marker).toHaveAttribute("href", "#" + await source.locator("xpath=ancestor::li[1]").getAttribute("id"));
});

test("keeps parent and member sessions separate across reload and tab changes", async ({ page }) => {
  await openChat(page, () => ({ messages: [message(1, "assistant", "Leader response")] }), [root, child]);
  await page.getByRole("button", { name: /Collaboration · 1/ }).click();
  const panel = page.getByRole("complementary", { name: "Collaboration" });
  await panel.getByRole("button", { name: /Review/ }).click();
  await expect(page).toHaveURL("/c/root?session_id=review");
  await page.reload();
  await expect(panel.getByText("Member response")).toBeVisible();
  await expect(panel.getByText("Leader response")).toHaveCount(0);
  await panel.getByRole("tab", { name: "Session tree" }).click();
  await expect(panel.getByText("Member response")).not.toBeVisible();
  await panel.getByRole("button", { name: "Close collaboration" }).click();
  await expect(page).toHaveURL("/c/root");
  await expect(page.getByText("Leader response")).toBeVisible();
});
