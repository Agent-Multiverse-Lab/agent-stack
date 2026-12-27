import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router";

import { ApiError } from "@/api/client";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import ChatPage from "./ChatPage";
import type {
  AgentRunRequestStreamEvent,
  AgentRunStreamEvent,
  QueueStateResponse,
  ThreadQueueSnapshotResponse,
} from "@/api/agent-run";
import type { ThreadDetailResponse } from "@/api/thread";

const mocks = vi.hoisted(() => ({
  getThreadDetail: vi.fn(),
  children: vi.fn(),
  answerChild: vi.fn(),
  getQueueSnapshot: vi.fn(),
  getRequest: vi.fn(),
  consume: vi.fn(),
  consumeRequest: vi.fn(),
  create: vi.fn(),
  resume: vi.fn(),
  cancel: vi.fn(),
  cancelQueued: vi.fn(),
  steerQueued: vi.fn(),
  continueQueue: vi.fn(),
}));
vi.mock("@/i18n", () => ({ useTranslation: () => ({ t: (value: string) => value }) }));
vi.mock("@/context/ModelContext", () => ({
  useModel: () => ({ models: [], selectedModelId: "model", loading: false, selectModel: () => {} }),
}));
vi.mock("@/pages/chat/components/AgentMessageComposer", () => ({
  AgentMessageComposer: ({
    draft,
    setDraft,
    submit,
    disabled,
  }: {
    draft: string;
    setDraft: (value: string) => void;
    submit: (policy?: "enqueue" | "steer") => void;
    disabled: boolean;
  }) => (
    <div>
      <Input
        aria-label="Message"
        value={draft}
        disabled={disabled}
        onChange={(event) => setDraft(event.target.value)}
      />
      <Button disabled={disabled} onClick={() => submit("enqueue")}>Queue</Button>
      <Button disabled={disabled} onClick={() => submit("steer")}>Steer now</Button>
    </div>
  ),
}));
vi.mock("@/pages/chat/components/AskUser", () => ({
  AskUser: ({ submit }: { submit: (answers: Record<string, string>) => void }) => (
    <Button onClick={() => submit({ database: "postgresql" })}>Answer question</Button>
  ),
}));
vi.mock("@/api/skill", () => ({ listAccessibleSkills: vi.fn().mockResolvedValue([{ slug: "report" }]) }));
vi.mock("@/api/agent-run", () => ({
  IDLE_QUEUE_STATE: {
    status: "idle",
    paused_reason: null,
    blocking_run_id: null,
    can_continue: false,
  },
  consumeAgentRunStream: mocks.consume,
  consumeAgentRunRequestStream: mocks.consumeRequest,
  getAgentRunRequest: mocks.getRequest,
  getThreadQueueSnapshot: mocks.getQueueSnapshot,
  continueThreadQueue: mocks.continueQueue,
  createAgentRun: mocks.create,
  resumeAgentRun: mocks.resume,
  cancelAgentRun: mocks.cancel,
  cancelQueuedAgentRunRequest: mocks.cancelQueued,
  steerQueuedAgentRunRequest: mocks.steerQueued,
  buildAgentRunStreamUrl: (runId: string, threadId: string) => `/runs/${runId}/events?thread=${threadId}`,
  buildAgentRunRequestStreamUrl: (requestId: string) => `/requests/${requestId}/events`,
}));
vi.mock("@/api/cooperation", () => ({ getCooperationTree: mocks.children }));
vi.mock("@/api/turn", async (original) => ({
  ...await original<typeof import("@/api/turn")>(),
  resumeTurn: mocks.answerChild,
}));
vi.mock("@/api/thread", () => ({
  getThreadDetail: mocks.getThreadDetail,
  createThread: vi.fn(),
  listChatAgents: vi.fn(),
}));
vi.mock("@/api/attachment", () => ({
  uploadChatAttachments: vi.fn(),
}));

const start = "2026-10-18T00:00:00Z";
const startMs = Date.parse(start);
const streams: { signal: AbortSignal; finish: () => void; emit: (event: AgentRunStreamEvent) => Promise<void> }[] = [];
const reqStreams: {
  requestId: string;
  signal: AbortSignal;
  emit: (event: AgentRunRequestStreamEvent) => Promise<void>;
  eof: (lastEvent?: AgentRunRequestStreamEvent | null) => void;
  fail: (error: Error) => void;
}[] = [];

const runningQueueState: QueueStateResponse = {
  status: "running",
  paused_reason: null,
  blocking_run_id: null,
  can_continue: false,
};

function makeSnapshot(
  requests: { request_id: string; dispatch_policy: string; queue_seq: number; content: string; created_at: string }[],
  queue: QueueStateResponse = runningQueueState,
): ThreadQueueSnapshotResponse {
  return {
    requests: requests.map((item, idx) => ({
      request_id: item.request_id,
      thread_id: "A",
      agent_id: "LeaderAgent",
      dispatch_policy: item.dispatch_policy,
      status: "queued",
      queue_seq: item.queue_seq,
      queue_position: idx + 1,
      model_spec: "model",
      content: item.content,
      run_id: null,
      stream_url: null,
      request_events_url: `/requests/${item.request_id}/events`,
      error: null,
      created_at: item.created_at,
      dispatched_at: null,
      updated_at: item.created_at,
    })),
    queue,
  };
}

function detail(id: string, startedAt: string | null = start): ThreadDetailResponse {
  return {
    thread: { thread_id: id, title: id, project_id: null, pinned: false, pinned_at: null, agent_id: "LeaderAgent", metadata: {}, created_at: start, updated_at: start },
    messages: [],
    active_run: { run_id: `run-${id}`, run_type: "chat", status: startedAt ? "running" : "pending", started_at: startedAt, finished_at: null, created_by_run_id: null, metadata: {} },
    pending_interaction: null,
    queued_requests: [],
    queue_state: runningQueueState,
    next_before_message_id: null,
  };
}

function event(extra: Partial<AgentRunStreamEvent>): AgentRunStreamEvent {
  return { id: "1-0", scope: "agent_run", type: "agent.session.turn.started", status: "running", run_id: "run-A", thread_id: "A", created_at: start, ...extra };
}

function Navigation() {
  const navigate = useNavigate();
  return <>{["A", "B"].map((id) => <Button key={id} onClick={() => navigate(`/c/${id}`)}>{id}</Button>)}</>;
}
function renderChat() {
  return render(<MemoryRouter initialEntries={["/c/A"]}><Navigation /><Routes><Route path="/c/:threadId" element={<ChatPage />} /></Routes></MemoryRouter>);
}

beforeEach(() => {
  // 清除未消费的一次性响应，避免上一用例提前退出后影响下一次重连。
  for (const mock of Object.values(mocks)) mock.mockReset();
  streams.length = 0;
  reqStreams.length = 0;
  HTMLElement.prototype.scrollTo = vi.fn();
  mocks.children.mockResolvedValue({ root_thread_id: "A", sessions: [] });
  mocks.getThreadDetail.mockImplementation(async (id: string) =>
    detail(id, id === "B" ? new Date(startMs + 1_000).toISOString() : start),
  );
  mocks.getQueueSnapshot.mockResolvedValue(makeSnapshot([]));
  mocks.consume.mockImplementation((url: string, signal: AbortSignal, emit: (event: AgentRunStreamEvent) => Promise<void>) => {
    const run_id = url.split("/")[2];
    return new Promise((resolve, reject) => {
      streams.push({ signal, emit, finish: () => resolve(event({ run_id, type: "agent.session.turn.completed", status: "completed" })) });
      signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
    });
  });
  mocks.consumeRequest.mockImplementation(
    (
      _threadId: string,
      requestId: string,
      signal: AbortSignal,
      onEvent?: (ev: AgentRunRequestStreamEvent) => void | Promise<void>,
    ) => {
      return new Promise((resolve, reject) => {
        reqStreams.push({
          requestId,
          signal,
          emit: async (ev) => {
            await onEvent?.(ev);
            if (ev.event !== "queued") resolve(ev);
          },
          eof: (lastEvent = null) => resolve(lastEvent),
          fail: (err) => reject(err),
        });
        signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
      });
    },
  );
});
afterEach(cleanup);

it("answers only the waiting child without replacing the parent stream", async () => {
  mocks.children.mockResolvedValueOnce({ root_thread_id: "A", sessions: [{
    thread_id: "child", turn_id: "task", run_id: "work", path: "/root/search", status: "waiting",
    pending_interaction: {
      name: "ask_user", created_by_run_id: "work", waitpoint_id: "point", questions: [],
    },
  }] });
  mocks.answerChild.mockResolvedValue({ run_id: "child-next" });
  renderChat();
  expect(await screen.findByText("/root/search")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Answer question" }));
  await waitFor(() => expect(mocks.answerChild).toHaveBeenCalledWith(
    { threadId: "child", turnId: "task" },
    {
      expected_run_id: "work", waitpoint_id: "point",
      request_id: expect.any(String), answers: { database: "postgresql" },
    },
  ));
  await waitFor(() => expect(screen.queryByText("/root/search")).toBeNull());
  expect(streams).toHaveLength(1);
  expect(streams[0].signal.aborted).toBe(false);
  expect(mocks.resume).not.toHaveBeenCalled();
});

it("submits answers for the interrupted run with a session and idempotency key", async () => {
  mocks.getThreadDetail.mockResolvedValue({
    ...detail("A"),
    active_run: null,
    pending_interaction: {
      name: "ask_user",
      created_by_run_id: "parent-run",
      questions: [{
        question_id: "database", question: "Database?",
        options: [{ label: "PostgreSQL", value: "postgresql" }],
      }],
    },
  });
  mocks.resume.mockResolvedValue({
    run_id: "resume-run", thread_id: "A", status: "pending",
    stream_url: "/runs/resume-run/events",
  });
  renderChat();
  fireEvent.click(await screen.findByRole("button", { name: "Answer question" }));
  await waitFor(() => expect(mocks.resume).toHaveBeenCalledWith("parent-run", {
    thread_id: "A", request_id: expect.any(String), answers: { database: "postgresql" },
  }));
  await waitFor(() => expect(streams).toHaveLength(1));
  expect(mocks.consume.mock.calls[0][0]).toBe("/runs/resume-run/events");
});

it("maintains active status after A to B to A while reconnecting the same Run", async () => {
  renderChat();
  await waitFor(() => expect(streams).toHaveLength(1));
  expect(screen.getByRole("status").textContent).toContain("Thinking");
  fireEvent.click(screen.getByRole("button", { name: "B" }));
  await waitFor(() => expect(streams).toHaveLength(2));
  expect(streams[0].signal.aborted).toBe(true);
  expect(screen.getByRole("status").textContent).toContain("Thinking");
  fireEvent.click(screen.getByRole("button", { name: "A" }));
  await waitFor(() => expect(streams).toHaveLength(3));
  expect(screen.getByRole("status").textContent).toContain("Thinking");
  expect(mocks.consume.mock.calls[2][0]).toBe(mocks.consume.mock.calls[0][0]);
  expect(mocks.create).not.toHaveBeenCalled();
  expect(mocks.resume).not.toHaveBeenCalled();
  expect(mocks.cancel).not.toHaveBeenCalled();
});

it("preserves active status as process activity appears and disappears", async () => {
  renderChat();
  await waitFor(() => expect(streams).toHaveLength(1));
  await act(() => streams[0].emit(event({ type: "agent.session.state.updated", agent_state: { agent_todo: [{ content: "Work", status: "in_progress" }] } })));
  expect(screen.getByText("Work")).toBeTruthy();
  expect(screen.getByRole("status").textContent).toMatch(/Thinking|Working/);
  await act(() => streams[0].emit(event({ type: "agent.session.state.updated", agent_state: { agent_todo: [] } })));
  expect(screen.queryByText("Work")).toBeNull();
  expect(screen.getByRole("status").textContent).toMatch(/Thinking|Working/);
});

it.each([null, "invalid"])("hydrates active status (%s) from running events", async (startedAt) => {
  mocks.getThreadDetail.mockResolvedValueOnce(detail("A", startedAt));
  renderChat();
  await waitFor(() => expect(streams).toHaveLength(1));
  expect(screen.getByRole("status").textContent).toContain("Thinking");
  await act(() => streams[0].emit(event({ created_at: "invalid" })));
  expect(screen.getByRole("status").textContent).toContain("Thinking");
  await act(() => streams[0].emit(event({ created_at: new Date(startMs + 300).toISOString() })));
  expect(screen.getByRole("status").textContent).toContain("Thinking");
  fireEvent.click(screen.getByRole("button", { name: "B" }));
  await waitFor(() => expect(streams).toHaveLength(2));
  fireEvent.click(screen.getByRole("button", { name: "A" }));
  await waitFor(() => expect(streams).toHaveLength(3));
  expect(screen.getByRole("status").textContent).toContain("Thinking");
});

it("removes Thinking status indicator after a terminal event", async () => {
  renderChat();
  await waitFor(() => expect(streams).toHaveLength(1));
  expect(screen.getByRole("status").textContent).toContain("Thinking");
  mocks.getThreadDetail.mockResolvedValue({ ...detail("A"), active_run: null });
  await act(() => streams[0].finish());
  await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
});

it("persists busy enqueue submissions immediately, supports reload recovery, optimistic delete, steer, and Request SSE handover", async () => {
  const queuedDrop = { request_id: "req-drop", dispatch_policy: "enqueue", queue_seq: 1, content: "Drop me", created_at: start };
  const queuedNext = { request_id: "req-next", dispatch_policy: "enqueue", queue_seq: 2, content: "Next question", created_at: start };

  renderChat();
  await waitFor(() => expect(streams).toHaveLength(1));

  // 1. 运行中发起 enqueue 立即调 POST 会话事件 并通过队列快照刷新等待区与 Request SSE，不中断当前流
  mocks.create.mockResolvedValueOnce({
    run_id: null, thread_id: "A", status: "queued", dispatch_policy: "enqueue",
    request_id: "req-drop", queue_position: 1, steering_run_id: null, stream_url: null,
  });
  mocks.getQueueSnapshot.mockResolvedValueOnce(makeSnapshot([queuedDrop]));

  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Drop me" } });
  fireEvent.click(screen.getByRole("button", { name: "Queue" }));
  await waitFor(() => expect(mocks.create).toHaveBeenCalledWith("Drop me", "A", [], "model", "enqueue", expect.any(String), { skills: ["report"] }));
  expect(await screen.findByText("Drop me")).toBeTruthy();
  expect(streams).toHaveLength(1);
  expect(streams[0].signal.aborted).toBe(false);
  expect(reqStreams.map((entry) => entry.requestId)).toEqual(["req-drop"]);

  // 2. 点击 Remove 乐观删除并调用 DELETE；失败时回滚并显示错误
  let rejectDelete!: (err: unknown) => void;
  mocks.cancelQueued.mockReturnValueOnce(new Promise((_resolve, reject) => { rejectDelete = reject; }));
  fireEvent.click(screen.getByRole("button", { name: "Remove" }));
  expect(screen.queryByText("Drop me")).toBeNull();
  await act(async () => rejectDelete(new Error("Delete failed")));
  expect(screen.getByText("Drop me")).toBeTruthy();
  expect(screen.getByRole("alert").textContent).toBe("Delete failed");

  // 3. 删除成功后保持清空并中止已取消条目的 Request SSE
  mocks.cancelQueued.mockResolvedValueOnce({ request_id: "req-drop", status: "cancelled" });
  mocks.getQueueSnapshot.mockResolvedValueOnce(makeSnapshot([]));
  fireEvent.click(screen.getByRole("button", { name: "Remove" }));
  await waitFor(() => expect(mocks.cancelQueued).toHaveBeenCalledTimes(2));
  expect(screen.queryByText("Drop me")).toBeNull();
  expect(reqStreams[0].signal.aborted).toBe(true);

  // 4. 切走会话再切回可从 ThreadDetailResponse.queued_requests 恢复，并支持原地升级 steer
  mocks.create.mockResolvedValueOnce({
    run_id: null, thread_id: "A", status: "queued", dispatch_policy: "enqueue",
    request_id: "req-next", queue_position: 1, steering_run_id: null, stream_url: null,
  });
  mocks.getQueueSnapshot.mockResolvedValueOnce(makeSnapshot([queuedNext]));
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Next question" } });
  fireEvent.click(screen.getByRole("button", { name: "Queue" }));
  expect(await screen.findByText("Next question")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "B" }));
  await waitFor(() => expect(streams).toHaveLength(2));
  mocks.getThreadDetail.mockResolvedValueOnce({ ...detail("A"), queued_requests: [queuedNext] });
  fireEvent.click(screen.getByRole("button", { name: "A" }));
  expect(await screen.findByText("Next question")).toBeTruthy();
  await waitFor(() => expect(streams).toHaveLength(3));

  mocks.steerQueued.mockResolvedValueOnce({
    run_id: null, thread_id: "A", status: "queued", dispatch_policy: "steer",
    request_id: "req-next", queue_position: 1, steering_run_id: "run-A", stream_url: null,
  });
  mocks.getQueueSnapshot.mockResolvedValueOnce(makeSnapshot([{ ...queuedNext, dispatch_policy: "steer" }]));
  fireEvent.click(screen.getByRole("button", { name: "Steer" }));
  await waitFor(() => expect(mocks.steerQueued).toHaveBeenCalledWith("A", "req-next"));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Steer" })).toBeNull());
  expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();

  // 5. 收到 end 后若详情短暂仍显示 queued，由 Request SSE 的 run_created 推送切流到新 Run
  mocks.getThreadDetail
    .mockResolvedValueOnce({ ...detail("A"), active_run: null, queued_requests: [{ ...queuedNext, dispatch_policy: "steer" }] })
    .mockResolvedValueOnce({
      ...detail("A"),
      active_run: { ...detail("A").active_run!, run_id: "next-run" },
      queued_requests: [],
    });
  await act(async () => streams[2].finish());
  await waitFor(() => expect(screen.getByText("Next question")).toBeTruthy());

  const activeReqStream = reqStreams.filter((entry) => entry.requestId === "req-next" && !entry.signal.aborted).at(-1)!;
  await act(async () => {
    await activeReqStream.emit({
      event: "run_created",
      request_id: "req-next",
      thread_id: "A",
      status: "dispatched",
      run_id: "next-run",
      stream_url: "/runs/next-run/events?thread=A",
    });
  });
  await waitFor(() => expect(streams).toHaveLength(4));
  expect(mocks.consume.mock.calls[3][0]).toBe("/runs/next-run/events?thread=A");
  expect(screen.queryByText("Next question")).toBeNull();
});

it("finishes an in-flight enqueue submission when Request SSE hands over to another Run", async () => {
  const earlier = { request_id: "req-earlier", dispatch_policy: "enqueue", queue_seq: 1, content: "Earlier request", created_at: start };
  const submitted = { request_id: "req-submitted", dispatch_policy: "enqueue", queue_seq: 2, content: "Overlapping request", created_at: start };
  mocks.getThreadDetail.mockResolvedValueOnce({ ...detail("A"), queued_requests: [earlier] });
  let finishSubmission!: (value: unknown) => void;
  mocks.create.mockReturnValueOnce(new Promise((resolve) => { finishSubmission = resolve; }));

  renderChat();
  await waitFor(() => expect(reqStreams).toHaveLength(1));
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: submitted.content } });
  fireEvent.click(screen.getByRole("button", { name: "Queue" }));
  await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));
  expect(screen.getByRole("button", { name: "Queue" })).toHaveProperty("disabled", true);

  mocks.getThreadDetail.mockResolvedValueOnce({
    ...detail("A"),
    active_run: { ...detail("A").active_run!, run_id: "promoted-run" },
    queued_requests: [],
  });
  await act(async () => reqStreams[0].emit({
    event: "run_created", request_id: earlier.request_id, thread_id: "A",
    status: "dispatched", run_id: "promoted-run", stream_url: "/runs/promoted-run/events?thread=A",
  }));
  await waitFor(() => expect(streams).toHaveLength(2));

  mocks.getQueueSnapshot.mockResolvedValueOnce(makeSnapshot([submitted]));
  await act(async () => finishSubmission({
    run_id: null, thread_id: "A", status: "queued", dispatch_policy: "enqueue",
    request_id: submitted.request_id, queue_position: 1, steering_run_id: null, stream_url: null,
  }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Queue" })).toHaveProperty("disabled", false));
  expect(screen.getByLabelText("Message")).toHaveProperty("value", "");
  expect(screen.getByText(submitted.content)).toBeTruthy();
  expect(streams[1].signal.aborted).toBe(false);

  mocks.create.mockResolvedValueOnce({
    run_id: null, thread_id: "A", status: "queued", dispatch_policy: "enqueue",
    request_id: "req-next", queue_position: 2, steering_run_id: null, stream_url: null,
  });
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Another request" } });
  fireEvent.click(screen.getByRole("button", { name: "Queue" }));
  await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(2));
  expect(mocks.create).toHaveBeenLastCalledWith("Another request", "A", [], "model", "enqueue", expect.any(String), { skills: ["report"] });
});

it("does not let an old submission clear a new submission after switching away and back", async () => {
  let finishOldSubmission!: (value: unknown) => void;
  let finishCurrentSubmission!: (value: unknown) => void;
  mocks.create
    .mockReturnValueOnce(new Promise((resolve) => { finishOldSubmission = resolve; }))
    .mockReturnValueOnce(new Promise((resolve) => { finishCurrentSubmission = resolve; }));
  renderChat();
  await waitFor(() => expect(streams).toHaveLength(1));
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Old submission" } });
  fireEvent.click(screen.getByRole("button", { name: "Queue" }));
  await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));

  fireEvent.click(screen.getByRole("button", { name: "B" }));
  await waitFor(() => expect(streams).toHaveLength(2));
  fireEvent.click(screen.getByRole("button", { name: "A" }));
  await waitFor(() => expect(streams).toHaveLength(3));
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Current submission" } });
  fireEvent.click(screen.getByRole("button", { name: "Queue" }));
  await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(2));

  await act(async () => finishOldSubmission({
    run_id: null, thread_id: "A", status: "queued", dispatch_policy: "enqueue",
    request_id: "req-old", queue_position: 1, steering_run_id: null, stream_url: null,
  }));
  expect(screen.getByLabelText("Message")).toHaveProperty("value", "Current submission");
  expect(screen.getByRole("button", { name: "Queue" })).toHaveProperty("disabled", true);
  expect(mocks.getQueueSnapshot).not.toHaveBeenCalled();

  await act(async () => finishCurrentSubmission({
    run_id: null, thread_id: "A", status: "queued", dispatch_policy: "enqueue",
    request_id: "req-current", queue_position: 2, steering_run_id: null, stream_url: null,
  }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Queue" })).toHaveProperty("disabled", false));
  expect(screen.getByLabelText("Message")).toHaveProperty("value", "");
  expect(mocks.getQueueSnapshot).toHaveBeenCalledTimes(1);
});

it("handles 409 already-promoted conflicts, paused Continue queue, and Request SSE poison-pill failure", async () => {
  const queuedItem = { request_id: "req-1", dispatch_policy: "enqueue", queue_seq: 1, content: "Manual run", created_at: start };
  mocks.getThreadDetail.mockResolvedValueOnce({ ...detail("A"), queued_requests: [queuedItem] });

  renderChat();
  await waitFor(() => expect(streams).toHaveLength(1));
  expect(await screen.findByText("Manual run")).toBeTruthy();

  // Remove 并发遇 409 run_id 时刷新并切流到新 active_run
  mocks.cancelQueued.mockRejectedValueOnce(new ApiError("请求已开始执行", 409, { detail: "请求已开始执行", run_id: "promoted-1" }));
  mocks.getThreadDetail.mockResolvedValueOnce({
    ...detail("A"),
    active_run: { ...detail("A").active_run!, run_id: "promoted-1" },
    queued_requests: [],
  });
  fireEvent.click(screen.getByRole("button", { name: "Remove" }));
  await waitFor(() => expect(streams).toHaveLength(2));
  expect(mocks.consume.mock.calls[1][0]).toBe("/runs/promoted-1/events?thread=A");

  // 验证 failed 终态：队列进入 paused，展示提示与 Continue queue（无 Run now），点击后调用 continue 并接流
  cleanup();
  streams.length = 0;
  reqStreams.length = 0;
  const consumeCallsBefore = mocks.consume.mock.calls.length;
  mocks.getThreadDetail.mockReset();
  mocks.getThreadDetail
    .mockResolvedValueOnce({
      ...detail("A"),
      active_run: { ...detail("A").active_run!, run_id: "run-fail" },
      queued_requests: [queuedItem],
    })
    .mockResolvedValueOnce({
      ...detail("A"),
      active_run: null,
      queued_requests: [queuedItem],
      queue_state: {
        status: "paused",
        paused_reason: "failed",
        blocking_run_id: "run-fail",
        can_continue: true,
      },
    })
    .mockResolvedValueOnce({
      ...detail("A"),
      active_run: { ...detail("A").active_run!, run_id: "manual-run" },
      queued_requests: [],
      queue_state: runningQueueState,
    });
  mocks.consume.mockImplementationOnce((_url: string, signal: AbortSignal) =>
    new Promise((resolve, reject) => {
      streams.push({ signal, emit: async () => {}, finish: () => resolve(event({ run_id: "run-fail", type: "agent.session.turn.failed", status: "failed", error: "Boom" })) });
      signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
    }),
  );

  renderChat();
  await waitFor(() => expect(streams).toHaveLength(1));
  await act(async () => streams[0].finish());

  const continueButton = await screen.findByRole("button", { name: "Continue queue" });
  expect(screen.getByText("Paused")).toBeTruthy();
  expect(screen.getByText("Previous run failed. Waiting queue is paused.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Run now" })).toBeNull();
  expect(screen.getByRole("alert").textContent).toBe("Agent execution failed");
  expect(screen.queryByText("Boom")).toBeNull();
  expect(mocks.getThreadDetail).toHaveBeenCalledTimes(2);

  // 验证 Request SSE 推送 failed（毒丸模型不可用）时提示错误并刷新队列快照
  const poisonStream = reqStreams.filter((entry) => entry.requestId === "req-1" && !entry.signal.aborted).at(-1)!;
  mocks.getQueueSnapshot.mockResolvedValueOnce(
    makeSnapshot([queuedItem], {
      status: "paused",
      paused_reason: "failed",
      blocking_run_id: "run-fail",
      can_continue: true,
    }),
  );
  await act(async () => {
    await poisonStream.emit({
      event: "failed",
      request_id: "req-1",
      thread_id: "A",
      status: "failed",
      error: "Model disabled",
    });
  });
  await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Model disabled"));

  mocks.consume.mockImplementationOnce((_url: string, signal: AbortSignal, emit: (ev: AgentRunStreamEvent) => Promise<void>) =>
    new Promise((resolve, reject) => {
      streams.push({ signal, emit, finish: () => resolve(event({ type: "agent.session.turn.completed", status: "completed" })) });
      signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
    }),
  );
  mocks.continueQueue.mockResolvedValueOnce({
    run_id: "manual-run", thread_id: "A", status: "pending",
    request_id: "req-1", model_spec: "model", stream_url: "/runs/manual-run/events?thread=A",
  });
  fireEvent.click(continueButton);
  await waitFor(() => expect(mocks.continueQueue).toHaveBeenCalledWith("A"));
  await waitFor(() => expect(streams).toHaveLength(2));
  expect(mocks.consume.mock.calls[consumeCallsBefore + 1][0]).toBe("/runs/manual-run/events?thread=A");
});

it("reconnects Request SSE after non-terminal EOF and hands over when dispatched", async () => {
  vi.useFakeTimers();
  try {
    const queuedItem = {
      request_id: "req-eof-reconnect",
      dispatch_policy: "enqueue",
      queue_seq: 1,
      content: "Wait for worker",
      created_at: start,
    };
    mocks.getThreadDetail.mockResolvedValueOnce({
      ...detail("A"),
      active_run: null,
      queued_requests: [queuedItem],
      queue_state: { status: "ready", paused_reason: null, blocking_run_id: null, can_continue: false },
    });

    renderChat();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(reqStreams).toHaveLength(1);

    const queuedEvent: AgentRunRequestStreamEvent = {
      event: "queued",
      request_id: queuedItem.request_id,
      thread_id: "A",
      status: "queued",
      position: 1,
    };
    await act(async () => {
      await reqStreams[0].emit(queuedEvent);
      reqStreams[0].eof(queuedEvent);
    });

    mocks.getRequest.mockResolvedValueOnce({
      request_id: queuedItem.request_id,
      thread_id: "A",
      agent_id: "LeaderAgent",
      dispatch_policy: "enqueue",
      status: "queued",
      queue_seq: 1,
      queue_position: 1,
      model_spec: "model",
      content: queuedItem.content,
      run_id: null,
      stream_url: null,
      request_events_url: `/requests/${queuedItem.request_id}/events`,
      error: null,
      created_at: start,
      dispatched_at: null,
      updated_at: start,
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(mocks.getRequest).toHaveBeenCalledWith(
      "A",
      queuedItem.request_id,
      expect.any(AbortSignal),
    );
    expect(reqStreams).toHaveLength(2);

    mocks.getThreadDetail.mockResolvedValueOnce({
      ...detail("A"),
      active_run: { ...detail("A").active_run!, run_id: "resumed-after-eof" },
      queued_requests: [],
      queue_state: runningQueueState,
    });
    await act(async () => {
      await reqStreams[1].emit({
        event: "run_created",
        request_id: queuedItem.request_id,
        thread_id: "A",
        status: "dispatched",
        run_id: "resumed-after-eof",
        stream_url: "/runs/resumed-after-eof/events?thread=A",
      });
    });
    expect(streams).toHaveLength(1);
    expect(mocks.consume.mock.calls[0][0]).toBe("/runs/resumed-after-eof/events?thread=A");
  } finally {
    vi.useRealTimers();
  }
});

it("hands over directly when Request SSE fails and status check reports dispatched", async () => {
  vi.useFakeTimers();
  const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
  try {
    const queuedItem = {
      request_id: "req-err-dispatched",
      dispatch_policy: "enqueue",
      queue_seq: 1,
      content: "Dispatched during outage",
      created_at: start,
    };
    mocks.getThreadDetail.mockResolvedValueOnce({
      ...detail("A"),
      active_run: null,
      queued_requests: [queuedItem],
      queue_state: { status: "ready", paused_reason: null, blocking_run_id: null, can_continue: false },
    });

    renderChat();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(reqStreams).toHaveLength(1);

    await act(async () => {
      reqStreams[0].fail(new Error("network drop"));
    });

    mocks.getRequest.mockResolvedValueOnce({
      request_id: queuedItem.request_id,
      thread_id: "A",
      agent_id: "LeaderAgent",
      dispatch_policy: "enqueue",
      status: "dispatched",
      queue_seq: 1,
      queue_position: null,
      model_spec: "model",
      content: queuedItem.content,
      run_id: "dispatched-during-drop",
      stream_url: "/runs/dispatched-during-drop/events?thread=A",
      request_events_url: `/requests/${queuedItem.request_id}/events`,
      error: null,
      created_at: start,
      dispatched_at: start,
      updated_at: start,
    });
    mocks.getThreadDetail.mockResolvedValueOnce({
      ...detail("A"),
      active_run: { ...detail("A").active_run!, run_id: "dispatched-during-drop" },
      queued_requests: [],
      queue_state: runningQueueState,
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(mocks.getRequest).toHaveBeenCalledWith(
      "A",
      queuedItem.request_id,
      expect.any(AbortSignal),
    );
    expect(reqStreams).toHaveLength(1);
    expect(streams).toHaveLength(1);
    expect(mocks.consume.mock.calls[0][0]).toBe("/runs/dispatched-during-drop/events?thread=A");
  } finally {
    warnSpy.mockRestore();
    vi.useRealTimers();
  }
});

it("stops Request SSE retry on error event or when switching threads during backoff", async () => {
  vi.useFakeTimers();
  try {
    const queuedItem = {
      request_id: "req-cancel-backoff",
      dispatch_policy: "enqueue",
      queue_seq: 1,
      content: "Backoff cancel test",
      created_at: start,
    };
    mocks.getThreadDetail
      .mockResolvedValueOnce({
        ...detail("A"),
        active_run: null,
        queued_requests: [queuedItem],
        queue_state: { status: "ready", paused_reason: null, blocking_run_id: null, can_continue: false },
      })
      .mockResolvedValueOnce({
        ...detail("B"),
        active_run: null,
        queued_requests: [],
      });

    renderChat();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(reqStreams).toHaveLength(1);

    await act(async () => {
      reqStreams[0].eof(null);
    });
    // Switch to thread B before 1s backoff elapses
    fireEvent.click(screen.getByRole("button", { name: "B" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(mocks.getRequest).not.toHaveBeenCalled();
    expect(reqStreams).toHaveLength(1);
  } finally {
    vi.useRealTimers();
  }
});

it("aborts an in-flight Request status check when switching threads", async () => {
  vi.useFakeTimers();
  try {
    const queuedItem = {
      request_id: "req-abort-status-check",
      dispatch_policy: "enqueue",
      queue_seq: 1,
      content: "Abort status check",
      created_at: start,
    };
    mocks.getThreadDetail
      .mockResolvedValueOnce({
        ...detail("A"),
        active_run: null,
        queued_requests: [queuedItem],
        queue_state: {
          status: "ready",
          paused_reason: null,
          blocking_run_id: null,
          can_continue: false,
        },
      })
      .mockResolvedValueOnce({
        ...detail("B"),
        active_run: null,
        queued_requests: [],
      });
    mocks.getRequest.mockImplementationOnce(
      (_threadId: string, _requestId: string, signal: AbortSignal) =>
        new Promise((_resolve, reject) => {
          signal.addEventListener(
            "abort",
            () => reject(new DOMException("Aborted", "AbortError")),
            { once: true },
          );
        }),
    );

    renderChat();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(reqStreams).toHaveLength(1);

    await act(async () => {
      reqStreams[0].eof(null);
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(mocks.getRequest).toHaveBeenCalledWith(
      "A",
      queuedItem.request_id,
      expect.any(AbortSignal),
    );
    const statusSignal = mocks.getRequest.mock.calls[0][2] as AbortSignal;
    expect(statusSignal.aborted).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: "B" }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(statusSignal.aborted).toBe(true);
    expect(reqStreams).toHaveLength(1);
  } finally {
    vi.useRealTimers();
  }
});

it("increases Request SSE backoff across repeated short queued connections", async () => {
  vi.useFakeTimers();
  try {
    const queuedItem = {
      request_id: "req-repeated-eof",
      dispatch_policy: "enqueue",
      queue_seq: 1,
      content: "Repeated disconnect",
      created_at: start,
    };
    const queuedEvent: AgentRunRequestStreamEvent = {
      event: "queued",
      request_id: queuedItem.request_id,
      thread_id: "A",
      status: "queued",
      position: 1,
    };
    mocks.getThreadDetail.mockResolvedValueOnce({
      ...detail("A"),
      active_run: null,
      queued_requests: [queuedItem],
      queue_state: {
        status: "ready",
        paused_reason: null,
        blocking_run_id: null,
        can_continue: false,
      },
    });
    mocks.getRequest.mockResolvedValue(makeSnapshot([queuedItem]).requests[0]);

    renderChat();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(reqStreams).toHaveLength(1);

    await act(async () => {
      await reqStreams[0].emit(queuedEvent);
      reqStreams[0].eof(queuedEvent);
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(mocks.getRequest).toHaveBeenCalledTimes(1);
    expect(reqStreams).toHaveLength(2);

    await act(async () => {
      await reqStreams[1].emit(queuedEvent);
      reqStreams[1].eof(queuedEvent);
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(mocks.getRequest).toHaveBeenCalledTimes(1);
    expect(reqStreams).toHaveLength(2);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(mocks.getRequest).toHaveBeenCalledTimes(2);
    expect(reqStreams).toHaveLength(3);
  } finally {
    vi.useRealTimers();
  }
});

it("resets Request SSE backoff after a stable connection", async () => {
  vi.useFakeTimers();
  try {
    const queuedItem = {
      request_id: "req-stable-reset",
      dispatch_policy: "enqueue",
      queue_seq: 1,
      content: "Stable reconnect",
      created_at: start,
    };
    const queuedEvent: AgentRunRequestStreamEvent = {
      event: "queued",
      request_id: queuedItem.request_id,
      thread_id: "A",
      status: "queued",
      position: 1,
    };
    mocks.getThreadDetail.mockResolvedValueOnce({
      ...detail("A"),
      active_run: null,
      queued_requests: [queuedItem],
      queue_state: {
        status: "ready",
        paused_reason: null,
        blocking_run_id: null,
        can_continue: false,
      },
    });
    mocks.getRequest.mockResolvedValue(makeSnapshot([queuedItem]).requests[0]);

    renderChat();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(reqStreams).toHaveLength(1);

    await act(async () => {
      await reqStreams[0].emit(queuedEvent);
      reqStreams[0].eof(queuedEvent);
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(mocks.getRequest).toHaveBeenCalledTimes(1);
    expect(reqStreams).toHaveLength(2);

    await act(async () => {
      await reqStreams[1].emit(queuedEvent);
      await vi.advanceTimersByTimeAsync(30000);
      reqStreams[1].eof(queuedEvent);
      await vi.advanceTimersByTimeAsync(999);
    });
    expect(mocks.getRequest).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(mocks.getRequest).toHaveBeenCalledTimes(2);
    expect(reqStreams).toHaveLength(3);
  } finally {
    vi.useRealTimers();
  }
});

it("keeps the composer available when Steer POST finishes after Request SSE run_created hands over", async () => {
  const queuedItem = {
    request_id: "req-steer-race",
    dispatch_policy: "enqueue",
    queue_seq: 1,
    content: "Promote via steer",
    created_at: start,
  };
  mocks.getThreadDetail.mockResolvedValueOnce({
    ...detail("A"),
    queued_requests: [queuedItem],
  });
  let finishSteer!: (value: unknown) => void;
  mocks.steerQueued.mockReturnValueOnce(
    new Promise((resolve) => {
      finishSteer = resolve;
    }),
  );

  renderChat();
  await waitFor(() => expect(reqStreams).toHaveLength(1));
  fireEvent.click(await screen.findByRole("button", { name: "Steer" }));
  await waitFor(() => expect(mocks.steerQueued).toHaveBeenCalledWith("A", queuedItem.request_id));
  expect(screen.getByLabelText("Message")).toHaveProperty("disabled", false);
  expect(screen.getByRole("button", { name: "Queue" })).toHaveProperty("disabled", false);

  mocks.getThreadDetail.mockResolvedValueOnce({
    ...detail("A"),
    active_run: { ...detail("A").active_run!, run_id: "steered-run" },
    queued_requests: [],
  });
  await act(async () => {
    await reqStreams[0].emit({
      event: "run_created",
      request_id: queuedItem.request_id,
      thread_id: "A",
      status: "dispatched",
      run_id: "steered-run",
      stream_url: "/runs/steered-run/events?thread=A",
    });
  });
  await waitFor(() => expect(streams).toHaveLength(2));

  await act(async () => {
    finishSteer({
      run_id: null,
      thread_id: "A",
      status: "queued",
      dispatch_policy: "steer",
      request_id: queuedItem.request_id,
      queue_position: 1,
      steering_run_id: "run-A",
      stream_url: null,
    });
  });

  await waitFor(() =>
    expect(screen.getByLabelText("Message")).toHaveProperty("disabled", false),
  );
  expect(screen.getByRole("button", { name: "Queue" })).toHaveProperty("disabled", false);
  expect(streams[1].signal.aborted).toBe(false);
});

it("releases continuingQueue when Continue queue POST finishes after Request SSE run_created hands over", async () => {
  const firstItem = {
    request_id: "req-paused-1",
    dispatch_policy: "enqueue",
    queue_seq: 1,
    content: "First paused request",
    created_at: start,
  };
  const secondItem = {
    request_id: "req-paused-2",
    dispatch_policy: "enqueue",
    queue_seq: 2,
    content: "Second paused request",
    created_at: start,
  };
  const pausedQueue: QueueStateResponse = {
    status: "paused",
    paused_reason: "failed",
    blocking_run_id: "run-prev-fail",
    can_continue: true,
  };

  mocks.getThreadDetail.mockResolvedValueOnce({
    ...detail("A"),
    active_run: null,
    queued_requests: [firstItem, secondItem],
    queue_state: pausedQueue,
  });

  let finishContinue!: (value: unknown) => void;
  mocks.continueQueue.mockReturnValueOnce(
    new Promise((resolve) => {
      finishContinue = resolve;
    }),
  );

  renderChat();
  await waitFor(() => expect(reqStreams).toHaveLength(2));
  const continueButton = await screen.findByRole("button", { name: "Continue queue" });
  fireEvent.click(continueButton);
  await waitFor(() => expect(mocks.continueQueue).toHaveBeenCalledWith("A"));
  expect(continueButton).toHaveProperty("disabled", true);

  mocks.getThreadDetail.mockResolvedValueOnce({
    ...detail("A"),
    active_run: { ...detail("A").active_run!, run_id: "continued-run" },
    queued_requests: [secondItem],
    queue_state: runningQueueState,
  });
  await act(async () => {
    await reqStreams[0].emit({
      event: "run_created",
      request_id: firstItem.request_id,
      thread_id: "A",
      status: "dispatched",
      run_id: "continued-run",
      stream_url: "/runs/continued-run/events?thread=A",
    });
  });
  await waitFor(() => expect(streams).toHaveLength(1));

  await act(async () => {
    finishContinue({
      run_id: "continued-run",
      thread_id: "A",
      status: "pending",
      request_id: firstItem.request_id,
      model_spec: "model",
      stream_url: "/runs/continued-run/events?thread=A",
    });
  });

  // Next pause should render an enabled Continue queue button
  mocks.getThreadDetail.mockResolvedValueOnce({
    ...detail("A"),
    active_run: null,
    queued_requests: [secondItem],
    queue_state: {
      status: "paused",
      paused_reason: "failed",
      blocking_run_id: "continued-run",
      can_continue: true,
    },
  });
  await act(async () => streams[0].finish());

  const nextContinueButton = await screen.findByRole("button", { name: "Continue queue" });
  expect(nextContinueButton).toHaveProperty("disabled", false);
});

it("does not let a stale thread A steer or continue response clear thread B busy state", async () => {
  const pausedQueue: QueueStateResponse = {
    status: "paused",
    paused_reason: "failed",
    blocking_run_id: "run-fail",
    can_continue: true,
  };
  const itemA = {
    request_id: "req-a",
    dispatch_policy: "enqueue",
    queue_seq: 1,
    content: "Thread A item",
    created_at: start,
  };
  const itemB = {
    request_id: "req-b",
    dispatch_policy: "enqueue",
    queue_seq: 1,
    content: "Thread B item",
    created_at: start,
  };

  mocks.getThreadDetail
    .mockResolvedValueOnce({
      ...detail("A"),
      active_run: null,
      queued_requests: [itemA],
      queue_state: pausedQueue,
    })
    .mockResolvedValueOnce({
      ...detail("B"),
      active_run: null,
      queued_requests: [itemB],
      queue_state: pausedQueue,
    });

  let finishContinueA!: (value: unknown) => void;
  let finishContinueB!: (value: unknown) => void;
  mocks.continueQueue
    .mockReturnValueOnce(new Promise((resolve) => { finishContinueA = resolve; }))
    .mockReturnValueOnce(new Promise((resolve) => { finishContinueB = resolve; }));

  renderChat();
  const btnA = await screen.findByRole("button", { name: "Continue queue" });
  fireEvent.click(btnA);
  await waitFor(() => expect(mocks.continueQueue).toHaveBeenCalledWith("A"));

  fireEvent.click(screen.getByRole("button", { name: "B" }));
  const btnB = await screen.findByRole("button", { name: "Continue queue" });
  await waitFor(() => expect(btnB).toHaveProperty("disabled", false));
  fireEvent.click(btnB);
  await waitFor(() => expect(mocks.continueQueue).toHaveBeenCalledWith("B"));
  expect(btnB).toHaveProperty("disabled", true);

  await act(async () => {
    finishContinueA({
      run_id: "run-a-new",
      thread_id: "A",
      status: "pending",
      request_id: itemA.request_id,
      model_spec: "model",
      stream_url: "/runs/run-a-new/events?thread=A",
    });
  });
  expect(btnB).toHaveProperty("disabled", true);

  mocks.getThreadDetail.mockResolvedValueOnce({
    ...detail("B"),
    active_run: { ...detail("B").active_run!, run_id: "run-b-new" },
    queued_requests: [],
    queue_state: runningQueueState,
  });
  await act(async () => {
    finishContinueB({
      run_id: "run-b-new",
      thread_id: "B",
      status: "pending",
      request_id: itemB.request_id,
      model_spec: "model",
      stream_url: "/runs/run-b-new/events?thread=B",
    });
  });
  await waitFor(() => expect(streams).toHaveLength(1));
});

it("keeps composer input enabled while a queued Steer request is in flight", async () => {
  const queuedItem = {
    request_id: "req-steer-only",
    dispatch_policy: "enqueue",
    queue_seq: 1,
    content: "Steer me",
    created_at: start,
  };
  mocks.getThreadDetail.mockResolvedValueOnce({
    ...detail("A"),
    queued_requests: [queuedItem],
  });
  let finishSteer!: (value: unknown) => void;
  mocks.steerQueued.mockReturnValueOnce(
    new Promise((resolve) => {
      finishSteer = resolve;
    }),
  );

  renderChat();
  const steerButton = await screen.findByRole("button", { name: "Steer" });
  fireEvent.click(steerButton);
  await waitFor(() => expect(mocks.steerQueued).toHaveBeenCalledWith("A", queuedItem.request_id));

  expect(steerButton).toHaveProperty("disabled", true);
  fireEvent.click(steerButton);
  expect(mocks.steerQueued).toHaveBeenCalledTimes(1);
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Next prompt" } });
  expect(screen.getByLabelText("Message")).toHaveProperty("disabled", false);
  expect(screen.getByRole("button", { name: "Queue" })).toHaveProperty("disabled", false);

  mocks.getQueueSnapshot.mockResolvedValueOnce(
    makeSnapshot([{ ...queuedItem, dispatch_policy: "steer" }]),
  );
  await act(async () => {
    finishSteer({
      run_id: null,
      thread_id: "A",
      status: "queued",
      dispatch_policy: "steer",
      request_id: queuedItem.request_id,
      queue_position: 1,
      steering_run_id: "run-A",
      stream_url: null,
    });
  });

  await waitFor(() => expect(screen.queryByRole("button", { name: "Steer" })).toBeNull());
  expect(screen.getByLabelText("Message")).toHaveProperty("value", "Next prompt");
  expect(screen.getByLabelText("Message")).toHaveProperty("disabled", false);
});
