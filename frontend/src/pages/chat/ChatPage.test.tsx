import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router";

import { installBrowserStubs } from "@/test/browserStubs";
import { ModelProvider } from "@/context/ModelContext";
import { ProjectProvider } from "@/context/ProjectProvider";
import { useProjects } from "@/context/projects";
import { NavMain } from "@/components/nav-main";
import { SidebarProvider } from "@/components/ui/sidebar";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import ChatPage from "@/pages/chat/ChatPage";
import { ArtifactCard } from "@/pages/chat/components/ArtifactCard";
import { Thinking } from "@/pages/chat/components/Thinking";
import { ToolCall } from "@/pages/chat/components/ToolCall";
import { AgentReasoningSection } from "@/pages/chat/components/messages/AgentReasoningSection";
import { AgentTasksSection } from "@/pages/chat/components/messages/AgentTasksSection";
import type { UploadedAttachmentResponse } from "@/api/attachment";
import type { ChatModelOption } from "@/types/model";

const mocks = vi.hoisted(() => ({
  t: (value: string) => value,
  listModels: vi.fn(),
  listKnowledgeBases: vi.fn(),
  getThreadDetail: vi.fn(),
  createThread: vi.fn(),
  generateThreadTitle: vi.fn(),
  renameThread: vi.fn(),
  listChatAgents: vi.fn(),
  createRun: vi.fn(),
  uploadAttachments: vi.fn(),
  listSandboxWorkspace: vi.fn(),
}));

vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ accessToken: "token" }) }));
vi.mock("@/api/cooperation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/cooperation")>()),
  getCooperationTree: async (threadId: string) => ({
    root_thread_id: threadId, sessions: [], stopped: false,
  }),
}));
vi.mock("@/api/knowledge", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/knowledge")>()),
  listKnowledgeBases: mocks.listKnowledgeBases,
}));
vi.mock("@/api/model", () => ({ listModels: mocks.listModels }));
vi.mock("@/api/project", () => ({
  listProjects: async () => [{ project_id: "proj-1", name: "Research" }],
}));
vi.mock("@/api/thread", () => ({
  createThread: mocks.createThread,
  generateThreadTitle: mocks.generateThreadTitle,
  renameThread: mocks.renameThread,
  getThreadDetail: mocks.getThreadDetail,
  listChatAgents: mocks.listChatAgents,
}));
vi.mock("@/api/attachment", () => ({
  uploadChatAttachments: mocks.uploadAttachments,
}));
vi.mock("@/api/sandbox", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/sandbox")>()),
  listSandboxWorkspace: mocks.listSandboxWorkspace,
}));
vi.mock("@/i18n", () => ({
  default: { t: (value: string) => value, language: "en" },
  useTranslation: () => ({ t: mocks.t, i18n: { language: "en" } }),
}));
vi.mock("@/pages/chat/hooks/useAgentRun", () => ({
  useAgentRun: () => ({
    state: {
      pendingInteraction: null,
      queuedRequests: [],
      queueState: {
        status: "idle",
        paused_reason: null,
        blocking_run_id: null,
        can_continue: false,
      },
      cancelling: false,
      resuming: false,
      continuingQueue: false,
    },
    getState: () => ({
      pendingInteraction: null,
      queuedRequests: [],
      continuingQueue: false,
    }),
    isActive: () => false,
    isSteerable: () => false,
    clearRun: () => {},
    restoreRunFromThread: () => null,
    setQueuedRequests: () => {},
    setQueueSnapshot: () => {},
    continueQueue: vi.fn(),
    createRun: mocks.createRun,
  }),
}));
vi.mock("@/pages/chat/components/ChatMessage", () => ({
  ChatMessage: ({ item }: { item?: { kind: string; content?: string } }) =>
    item?.kind === "human" && item.content ? <p>{item.content}</p> : null,
}));
vi.mock("@/pages/chat/components/AgentMessageComposer", () => ({
  AgentMessageComposer: (props: {
    draft: string;
    setDraft: (draft: string) => void;
    agentId?: string;
    selectAgent?: (id: string) => void;
    modelId: string;
    models: ChatModelOption[];
    selectModel: (model: string) => void;
    attachments: UploadedAttachmentResponse[];
    upload: (files: File[]) => void;
    submit: () => void;
    disabled: boolean;
  }) => (
    <div>
      <Input aria-label="Question" value={props.draft} onChange={(event) => props.setDraft(event.target.value)} />
      <output aria-label="Agent">{props.agentId}</output>
      <Button onClick={() => props.selectAgent?.("research")}>Choose Research</Button>
      <output aria-label="Model">{props.modelId}</output>
      {props.models.map((model) => (
        <Button key={model.id} onClick={() => props.selectModel(model.id)}>{model.name}</Button>
      ))}
      <output aria-label="Attachments">{props.attachments.map((item) => item.file_name).join(",")}</output>
      <Button
        type="button"
        onClick={() => props.upload([new File(["draft"], "draft.txt", { type: "text/plain" })])}
      >
        Upload
      </Button>
      <Button type="button" disabled={props.disabled} onClick={props.submit}>Submit</Button>
    </div>
  ),
}));

const qwen = "dashscope:qwen4-max";
const deepseek = "deepseek:deepseek-flash";
const catalog = {
  dashscope: {
    provider_id: "dashscope",
    display_name: "Qwen",
    models: [{ model_id: "qwen4-max", category: "chat" as const, capabilities: [] }],
  },
  deepseek: {
    provider_id: "deepseek",
    display_name: "DeepSeek",
    models: [{ model_id: "deepseek-flash", category: "chat" as const, capabilities: [] }],
  },
};

const thread = {
  uid: "user-1", thread_id: "thread-1", title: "Session", agent_id: "LeaderAgent",
  metadata: {}, config_snapshot: { model_spec: deepseek }, created_at: "2026-10-14T00:00:00Z", updated_at: "2026-10-14T00:00:00Z",
};

beforeEach(() => {
  vi.clearAllMocks();
  HTMLElement.prototype.scrollTo = vi.fn();
  mocks.listModels.mockResolvedValue(catalog);
  mocks.listChatAgents.mockResolvedValue([{ id: "LeaderAgent", name: "Leader", description: "" }]);
  mocks.createThread.mockResolvedValue(thread);
  mocks.generateThreadTitle.mockResolvedValue({ title: "Greeting" });
  mocks.renameThread.mockResolvedValue({ ...thread, title: "Greeting" });
  mocks.createRun.mockResolvedValue({ run_id: "run-1", status: "pending" });
  mocks.uploadAttachments.mockResolvedValue([{
    file_id: "file-1",
    file_name: "draft.txt",
    content_type: "text/plain",
    file_size: 5,
    bucket_name: "attachments",
    object_name: "draft.txt",
    access_url: "/files/file-1",
  }]);
  mocks.getThreadDetail.mockResolvedValue({
    thread, messages: [], active_run: null, pending_interaction: null, next_before_message_id: null,
  });
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function renderChat(path: string) {
  return render(
    <ModelProvider>
      <MemoryRouter initialEntries={[path]}>
        <Link to="/?project=proj-2">Select a project</Link>
        <Routes>
          <Route path="/" element={<ChatPage />} />
          <Route path="/c/:threadId" element={<ChatPage />} />
        </Routes>
      </MemoryRouter>
    </ModelProvider>,
  );
}

it("binds the selected model while creating a session and its first Run", async () => {
  renderChat("/");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));
  fireEvent.click(screen.getByRole("button", { name: "deepseek-flash" }));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Hello" } });
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.createRun).toHaveBeenCalled());
  expect(mocks.createThread).toHaveBeenCalledWith("LeaderAgent", deepseek, undefined);
  expect(mocks.createRun).toHaveBeenCalledWith(expect.objectContaining({ threadId: "thread-1", modelSpec: deepseek }));
  await waitFor(() => expect(mocks.renameThread).toHaveBeenCalledWith("thread-1", "Greeting"));
  expect(mocks.generateThreadTitle).toHaveBeenCalledWith("thread-1", "Hello");
});

it("starts a session with the first public agent without requiring a specific slug", async () => {
  mocks.listChatAgents.mockResolvedValue([{ id: "research", name: "Research", description: "" }]);
  mocks.createThread.mockResolvedValue({ ...thread, agent_id: "research" });
  renderChat("/");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Check the data" } });
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.createRun).toHaveBeenCalled());
  expect(mocks.createThread).toHaveBeenCalledWith("research", qwen, undefined);
  expect(mocks.createRun).toHaveBeenCalledWith(expect.objectContaining({ agentId: "research" }));
});

it("uses the linked agent for resources and the first turn, preserving it when choosing a project", async () => {
  function ProjectChoice() {
    const { choose } = useProjects();
    return <Button onClick={() => choose("proj-1")}>Choose project</Button>;
  }
  mocks.listChatAgents.mockResolvedValue([{ id: "LeaderAgent" }, { id: "research" }]);
  mocks.createThread.mockResolvedValue({ ...thread, agent_id: "research" });
  render(
    <ModelProvider>
      <MemoryRouter initialEntries={["/?agent_id=research"]}>
        <ProjectProvider><ProjectChoice /><ChatPage /></ProjectProvider>
      </MemoryRouter>
    </ModelProvider>,
  );
  await waitFor(() => expect(screen.getByLabelText("Agent").textContent).toBe("research"));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Draft" } });
  fireEvent.click(screen.getByText("Choose project"));
  expect(screen.getByLabelText("Agent").textContent).toBe("research");
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(mocks.createRun).toHaveBeenCalledWith(expect.objectContaining({ agentId: "research", query: "Draft" })));
  expect(mocks.createThread).toHaveBeenCalledWith("research", qwen, "proj-1");
});

it("keeps a draft until an unavailable linked agent is explicitly replaced", async () => {
  mocks.listChatAgents.mockResolvedValue([{ id: "LeaderAgent" }, { id: "research" }]);
  renderChat("/?agent_id=missing&project=proj-1");
  expect((await screen.findByRole("alert")).textContent).toContain("This agent is unavailable");
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Keep me" } });
  fireEvent.click(screen.getByText("Submit"));
  expect(mocks.createThread).not.toHaveBeenCalled();
  expect(screen.getByLabelText("Question")).toHaveProperty("value", "Keep me");
  fireEvent.click(screen.getByText("Choose Research"));
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(mocks.createThread).toHaveBeenCalledWith("research", qwen, "proj-1"));
});

it("retries a failed agent catalog without silently substituting the first agent", async () => {
  mocks.listChatAgents.mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue([{ id: "LeaderAgent" }, { id: "research" }]);
  renderChat("/?agent_id=research");
  fireEvent.click(await screen.findByText("Retry"));
  await waitFor(() => expect(screen.getByLabelText("Agent").textContent).toBe("research"));
  expect(screen.queryByRole("alert")).toBeNull();
});

it("keeps an unsent draft when choosing a different project", async () => {
  renderChat("/?project=proj-1");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Draft" } });
  fireEvent.click(screen.getByRole("link", { name: "Select a project" }));
  expect(screen.getByLabelText("Question")).toHaveProperty("value", "Draft");
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.createThread).toHaveBeenCalledWith("LeaderAgent", qwen, "proj-2"));
});

it("inherits a directly opened session's project when submitting the next chat", async () => {
  function NewChatLink() {
    const { newChatUrl } = useProjects();
    return <SidebarProvider><NavMain items={[{ title: "New chat", url: newChatUrl }]} /></SidebarProvider>;
  }
  let resolveDetail!: (detail: unknown) => void;
  mocks.getThreadDetail.mockReturnValueOnce(new Promise((resolve) => { resolveDetail = resolve; }));
  render(
    <ModelProvider>
      <MemoryRouter initialEntries={["/c/thread-1"]}>
        <ProjectProvider>
          <NewChatLink />
          <Routes>
            <Route path="/" element={<ChatPage />} />
            <Route path="/c/:threadId" element={<ChatPage />} />
          </Routes>
        </ProjectProvider>
      </MemoryRouter>
    </ModelProvider>,
  );
  await waitFor(() => expect(mocks.getThreadDetail).toHaveBeenCalled());
  expect(screen.getByRole("button", { name: "New chat" })).toHaveProperty("disabled", true);
  resolveDetail({
    thread: { ...thread, project_id: "proj-1" }, messages: [], active_run: null, pending_interaction: null,
  });
  const newChat = await screen.findByRole("link", { name: "New chat" });
  expect(newChat.getAttribute("href")).toBe("/?project=proj-1");
  fireEvent.click(newChat);
  expect(await screen.findByRole("button", { name: "Research" })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Continue" } });
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.createThread).toHaveBeenCalledWith("LeaderAgent", expect.any(String), "proj-1"));
});

it("binds a new session to the project selected in the sidebar", async () => {
  renderChat("/?project=proj-1");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Hello" } });
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.createThread).toHaveBeenCalledWith("LeaderAgent", qwen, "proj-1"));
});

it("submits the Run without waiting for title generation", async () => {
  mocks.generateThreadTitle.mockReturnValueOnce(new Promise(() => {}));
  renderChat("/");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Hello" } });
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.generateThreadTitle).toHaveBeenCalled());
  expect(mocks.createRun).toHaveBeenCalledTimes(1);
  expect(mocks.renameThread).not.toHaveBeenCalled();
});

it("does not regenerate the title for a session with messages", async () => {
  mocks.getThreadDetail.mockResolvedValue({
    thread,
    messages: [{
      message_id: 1, role: "user", content: "Earlier question", image_content: null,
      message_type: "text", status: "completed", request_id: null, run: null,
      attachments: [], created_at: thread.created_at, updated_at: thread.updated_at,
    }],
    active_run: null, pending_interaction: null, next_before_message_id: null,
  });
  renderChat("/c/thread-1");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(deepseek));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Another question" } });
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.createRun).toHaveBeenCalled());
  expect(mocks.generateThreadTitle).not.toHaveBeenCalled();
});

it("restores a session model without resetting a later explicit selection", async () => {
  renderChat("/c/thread-1");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(deepseek));
  expect(screen.getByRole("heading", { name: "Session" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "qwen4-max" }));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "New message" } });
  expect(screen.getByLabelText("Model").textContent).toBe(qwen);
});

it("restores the binding when the model catalog arrives after the session", async () => {
  let resolveCatalog!: (value: typeof catalog) => void;
  mocks.listModels.mockReturnValueOnce(new Promise((resolve) => { resolveCatalog = resolve; }));
  renderChat("/c/thread-1");
  await waitFor(() => expect(mocks.getThreadDetail).toHaveBeenCalledWith("thread-1", expect.any(AbortSignal)));
  resolveCatalog(catalog);
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(deepseek));
});

it("restores the draft and attachments when creating the first session fails", async () => {
  mocks.createThread.mockRejectedValueOnce(new Error("Thread creation failed"));
  renderChat("/");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));

  fireEvent.change(screen.getByLabelText("Question"), {
    target: { value: "Keep this draft" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Upload" }));
  await waitFor(() =>
    expect(screen.getByLabelText("Attachments").textContent).toBe("draft.txt"),
  );
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));

  await waitFor(() =>
    expect(screen.getByRole("alert").textContent).toBe("Thread creation failed"),
  );
  expect((screen.getByLabelText("Question") as HTMLInputElement).value).toBe(
    "Keep this draft",
  );
  expect(screen.getByLabelText("Attachments").textContent).toBe("draft.txt");
  expect(mocks.createRun).not.toHaveBeenCalled();
});

it("opens the right workspace sidebar with Agent state and Workspace files tabs", async () => {
  mocks.listSandboxWorkspace.mockResolvedValue({ entries: [] });
  renderChat("/c/thread-1");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(deepseek));

  expect(screen.queryByRole("complementary", { name: "Workspace sidebar" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Open workspace" }));

  const sidebar = screen.getByRole("complementary", { name: "Workspace sidebar" });
  expect(sidebar).toBeTruthy();
  expect(screen.getByRole("tab", { name: "Agent state" })).toBeTruthy();
  expect(screen.getByRole("tab", { name: "Workspace files" }).getAttribute("aria-selected")).toBe("true");
  const status = screen.getByRole("button", { name: "Status" });
  fireEvent.click(status);
  expect(status.getAttribute("aria-expanded")).toBe("true");
  expect(screen.getByRole("tab", { name: "Agent state" }).getAttribute("aria-selected")).toBe("true");
  fireEvent.click(status);
  expect(screen.queryByRole("complementary", { name: "Workspace sidebar" })).toBeNull();
  fireEvent.click(status);

  fireEvent.click(screen.getByRole("button", { name: "Close workspace" }));
  expect(screen.queryByRole("complementary", { name: "Workspace sidebar" })).toBeNull();
});

it("loads earlier messages when next_before_message_id is present and preserves scroll position", async () => {
  mocks.getThreadDetail
    .mockResolvedValueOnce({
      thread,
      messages: [
        {
          message_id: 20, role: "user", content: "Recent question", image_content: null,
          message_type: "text", status: "completed", request_id: null, run: null,
          attachments: [], created_at: thread.created_at, updated_at: thread.updated_at,
        },
      ],
      active_run: null,
      pending_interaction: null,
      next_before_message_id: 20,
    })
    .mockResolvedValueOnce({
      thread,
      messages: [
        {
          message_id: 10, role: "user", content: "Earlier question", image_content: null,
          message_type: "text", status: "completed", request_id: null, run: null,
          attachments: [], created_at: thread.created_at, updated_at: thread.updated_at,
        },
      ],
      active_run: null,
      pending_interaction: null,
      next_before_message_id: null,
    });

  const { container } = renderChat("/c/thread-1");
  const loadMoreButton = await screen.findByRole("button", { name: "Load more" });
  expect(screen.getByText("Recent question")).toBeTruthy();

  const scroller = container.querySelector(".overflow-y-auto") as HTMLElement;
  Object.defineProperty(scroller, "scrollHeight", {
    configurable: true,
    get: () => scroller.querySelectorAll("p").length * 300 + 100,
  });
  scroller.scrollTop = 50;

  fireEvent.click(loadMoreButton);
  await screen.findByText("Earlier question");
  expect(mocks.getThreadDetail).toHaveBeenCalledWith(
    "thread-1",
    expect.any(AbortSignal),
    { before_message_id: 20 },
  );
  expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  expect(scroller.scrollTop).toBe(350);
});

it("dispatches thread-title-updated immediately after createThread even for attachment-only first messages", async () => {
  const onTitleUpdated = vi.fn();
  window.addEventListener("thread-title-updated", onTitleUpdated);
  try {
    renderChat("/");
    await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));
    fireEvent.click(screen.getByRole("button", { name: "Upload" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Attachments").textContent).toBe("draft.txt"),
    );
    fireEvent.click(screen.getByRole("button", { name: "Submit" }));
    await waitFor(() => expect(mocks.createRun).toHaveBeenCalled());
    expect(mocks.generateThreadTitle).not.toHaveBeenCalled();
    expect(onTitleUpdated).toHaveBeenCalledTimes(1);
  } finally {
    window.removeEventListener("thread-title-updated", onTitleUpdated);
  }
});

it("lets users dismiss the error banner and ensures runtime errors override stale upload errors", async () => {
  mocks.uploadAttachments.mockRejectedValueOnce(new Error("Upload too large"));
  mocks.renameThread.mockRejectedValueOnce(new Error("Rename failed"));
  renderChat("/c/thread-1");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(deepseek));

  fireEvent.click(screen.getByRole("button", { name: "Upload" }));
  await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Upload too large"));

  // A newer runtime error (outside beginSubmission) must not be shadowed by the stale uploadError.
  fireEvent.click(screen.getByRole("button", { name: "Session" }));
  const titleInput = screen.getByLabelText("Session title");
  fireEvent.change(titleInput, { target: { value: "Renamed" } });
  fireEvent.blur(titleInput);
  await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Rename failed"));

  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("alert")).toBeNull();

  // Dismissing also clears a standalone uploadError.
  mocks.uploadAttachments.mockRejectedValueOnce(new Error("Upload blocked"));
  fireEvent.click(screen.getByRole("button", { name: "Upload" }));
  await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Upload blocked"));
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("alert")).toBeNull();
});

it("fetches ArtifactCard file size once streamed artifact status becomes generated", async () => {
  mocks.listSandboxWorkspace.mockResolvedValue({
    entries: [{ name: "report.md", path: "/workspace/report.md", kind: "file", size: 2048 }],
  });
  const { rerender } = render(
    <ArtifactCard
      threadId="thread-1"
      artifact={{ path: "/workspace/report.md", name: "report.md", status: "generating" }}
    />,
  );
  expect(mocks.listSandboxWorkspace).not.toHaveBeenCalled();

  rerender(
    <ArtifactCard
      threadId="thread-1"
      artifact={{ path: "/workspace/report.md", name: "report.md", status: "generated" }}
    />,
  );
  await screen.findByText(/2\.0 KB/);
  expect(mocks.listSandboxWorkspace).toHaveBeenCalledWith("thread-1", "/workspace");
});

it("restores visible keyboard focus rings on collapsible chat triggers", () => {
  const { container } = render(
    <>
      <Thinking active={false} label="Execution process"><div>Body</div></Thinking>
      <ToolCall event={{ type: "tool_call", name: "calculator", status: "completed" }} />
      <AgentReasoningSection content="Step 1" />
      <AgentTasksSection todos={[{ content: "Inspect", status: "pending" }]} />
    </>,
  );
  const buttons = Array.from(container.querySelectorAll("button"));
  expect(buttons).toHaveLength(4);
  for (const btn of buttons) {
    expect(btn.className).toContain("focus-visible:ring-2");
    expect(btn.className).toContain("focus-visible:ring-ring/25");
    expect(btn.className).not.toContain("focus-visible:ring-0");
    expect(btn.className).not.toContain("focus-visible:outline-none");
  }
});

it("shows session actions only on existing chats and caps rename input at 255 characters", async () => {
  const { unmount } = renderChat("/");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));
  expect(screen.getByRole("heading", { name: "Welcome to AM" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "New chat" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Open workspace" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Status" })).toBeNull();
  unmount();

  renderChat("/c/thread-1");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(deepseek));
  fireEvent.click(screen.getByRole("button", { name: "Session" }));
  const titleInput = screen.getByLabelText("Session title") as HTMLInputElement;
  expect(titleInput.maxLength).toBe(255);
});

it("keeps explicit knowledge choices by ID across project changes and clears them after creation", async () => {
  installBrowserStubs();
  mocks.listKnowledgeBases.mockResolvedValue([
    { kb_id: "kb-1", name: "Reports", description: "Finance", status: "active" },
    { kb_id: "kb-2", name: "Reports", description: "Team", status: "active" },
    { kb_id: "kb-3", name: "Archive", description: "", status: "inactive" },
  ]);
  renderChat("/");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));
  fireEvent.click(screen.getByRole("button", { name: "deepseek-flash" }));
  expect(mocks.listKnowledgeBases).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Select knowledge bases" }));
  fireEvent.click(await screen.findByRole("checkbox", { name: /Finance/ }));
  expect(screen.queryByText("Archive")).toBeNull();
  const search = screen.getByRole("searchbox", { name: "Search knowledge bases" });
  fireEvent.change(search, { target: { value: "TEAM" } });
  expect(screen.queryByRole("checkbox", { name: /Finance/ })).toBeNull();
  fireEvent.click(screen.getByRole("checkbox", { name: /Team/ }));
  fireEvent.keyDown(search, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("searchbox")).toBeNull());
  fireEvent.click(screen.getByRole("link", { name: "Select a project" }));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Summarize the reports" } });
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.createThread).toHaveBeenCalledWith("LeaderAgent", deepseek, "proj-2", undefined, ["kb-1", "kb-2"]));
  await waitFor(() => expect(mocks.createRun).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.queryByRole("button", { name: /Reports/ })).toBeNull());
  fireEvent.click(screen.getByRole("link", { name: "Select a project" }));
  expect(await screen.findByRole("button", { name: "Select knowledge bases" })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "@knowledge:Reports" } });
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.createThread).toHaveBeenLastCalledWith("LeaderAgent", deepseek, "proj-2"));
});

it("retries the knowledge catalog and lets users clear their choices", async () => {
  installBrowserStubs();
  mocks.listKnowledgeBases.mockRejectedValueOnce(new Error("unavailable"))
    .mockResolvedValue([{ kb_id: "kb-1", name: "Guides", description: "", status: "active" }]);
  renderChat("/");
  fireEvent.click(screen.getByRole("button", { name: "Select knowledge bases" }));
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  const choice = await screen.findByRole("checkbox", { name: /Guides/ });
  fireEvent.click(choice);
  expect(choice.getAttribute("aria-checked")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "Clear selection" }));
  expect(choice.getAttribute("aria-checked")).toBe("false");
  expect(screen.getByRole("button", { name: "Clear selection" })).toHaveProperty("disabled", true);
});
