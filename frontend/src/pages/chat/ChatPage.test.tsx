import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";

import { ModelProvider } from "@/context/ModelContext";
import { ApiError } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import ChatPage from "@/pages/chat/ChatPage";
import type { UploadedAttachmentResponse } from "@/api/attachment";
import type { ChatModelOption } from "@/types/model";

const mocks = vi.hoisted(() => ({
  listModels: vi.fn(),
  getThreadDetail: vi.fn(),
  createThread: vi.fn(),
  checkThreadWorkdir: vi.fn(async () => undefined),
  generateThreadTitle: vi.fn(),
  renameThread: vi.fn(),
  listChatAgents: vi.fn(),
  createRun: vi.fn(),
  uploadAttachments: vi.fn(),
}));

vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ accessToken: "token" }) }));
vi.mock("@/api/model", () => ({ listModels: mocks.listModels }));
vi.mock("@/api/thread", () => ({
  createThread: mocks.createThread,
  checkThreadWorkdir: mocks.checkThreadWorkdir,
  generateThreadTitle: mocks.generateThreadTitle,
  renameThread: mocks.renameThread,
  getThreadDetail: mocks.getThreadDetail,
  listChatAgents: mocks.listChatAgents,
}));
vi.mock("@/api/attachment", () => ({
  uploadChatAttachments: mocks.uploadAttachments,
}));
vi.mock("@/i18n", () => ({ useTranslation: () => ({ t: (value: string) => value }) }));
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
vi.mock("@/pages/chat/components/ChatMessage", () => ({ ChatMessage: () => null }));
vi.mock("@/pages/chat/components/AgentMessageComposer", () => ({
  AgentMessageComposer: (props: {
    draft: string;
    setDraft: (draft: string) => void;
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
  metadata: { model_spec: deepseek }, created_at: "2026-10-14T00:00:00Z", updated_at: "2026-10-14T00:00:00Z",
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

afterEach(cleanup);

function renderChat(path: string) {
  return render(
    <ModelProvider>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/" element={<ChatPage />} />
          <Route path="/c/:threadId" element={<ChatPage />} />
        </Routes>
      </MemoryRouter>
    </ModelProvider>,
  );
}

it("warns when the directory is lost and rechecks after restoration", async () => {
  mocks.checkThreadWorkdir.mockRejectedValueOnce(new ApiError("Restore the project folder", 409));
  renderChat("/c/thread-1");
  await screen.findByText("Restore the project folder");
  expect(mocks.getThreadDetail).toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(screen.queryByText("Restore the project folder")).toBeNull());
  expect(mocks.checkThreadWorkdir).toHaveBeenCalledTimes(2);
});

it("binds the selected model while creating a session and its first Run", async () => {
  renderChat("/");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));
  fireEvent.click(screen.getByRole("button", { name: "deepseek-flash" }));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Hello" } });
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.createRun).toHaveBeenCalled());
  expect(mocks.createThread).toHaveBeenCalledWith("LeaderAgent", deepseek, undefined, "Hello", expect.any(String));
  expect(mocks.createRun).toHaveBeenCalledWith(expect.objectContaining({ threadId: "thread-1", modelSpec: deepseek }));
  await waitFor(() => expect(mocks.renameThread).toHaveBeenCalledWith("thread-1", "Greeting"));
  expect(mocks.generateThreadTitle).toHaveBeenCalledWith("thread-1", "Hello");
});

it("binds project chats when sending the first message and reuses the key on retry", async () => {
  mocks.createThread.mockRejectedValueOnce(new Error("Connection failed"));
  renderChat("/?project=proj-1");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Read" } });
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.createRun).toHaveBeenCalled());
  expect(mocks.createThread).toHaveBeenCalledWith("LeaderAgent", qwen, "proj-1", "", expect.any(String));
  expect(mocks.createThread.mock.calls[1]).toEqual(mocks.createThread.mock.calls[0]);
});

it("starts a session with the first public agent without requiring a specific slug", async () => {
  mocks.listChatAgents.mockResolvedValue([{ id: "research", name: "Research", description: "" }]);
  mocks.createThread.mockResolvedValue({ ...thread, agent_id: "research" });
  renderChat("/");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(qwen));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Check the data" } });
  fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  await waitFor(() => expect(mocks.createRun).toHaveBeenCalled());
  expect(mocks.createThread).toHaveBeenCalledWith("research", qwen, undefined, "Check the data", expect.any(String));
  expect(mocks.createRun).toHaveBeenCalledWith(expect.objectContaining({ agentId: "research" }));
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
  await waitFor(() => expect(mocks.getThreadDetail).toHaveBeenCalledWith("thread-1"));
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
  renderChat("/c/thread-1");
  await waitFor(() => expect(screen.getByLabelText("Model").textContent).toBe(deepseek));

  expect(screen.queryByRole("complementary", { name: "Workspace sidebar" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Open workspace" }));

  const sidebar = screen.getByRole("complementary", { name: "Workspace sidebar" });
  expect(sidebar).toBeTruthy();
  expect(screen.getByRole("tab", { name: "Agent state" })).toBeTruthy();
  expect(screen.getByRole("tab", { name: "Workspace files" })).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Close workspace" }));
  expect(screen.queryByRole("complementary", { name: "Workspace sidebar" })).toBeNull();
});
