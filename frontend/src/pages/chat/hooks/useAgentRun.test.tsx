import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { useAgentRun } from "@/pages/chat/hooks/useAgentRun";
import { useThread } from "@/pages/chat/hooks/useThread";
import type { AgentRunEndEvent, AgentRunStreamEvent } from "@/api/agent-run";
import type { ThreadDetailResponse } from "@/api/thread";

const mocks = vi.hoisted(() => ({
  skills: vi.fn().mockResolvedValue([]),
  createRun: vi.fn(),
  consumeStream: vi.fn(),
  cancelRun: vi.fn(),
  resumeRun: vi.fn(),
  resumeTurn: vi.fn(),
  cancelTurn: vi.fn(),
  cancelQueued: vi.fn(),
  steerQueued: vi.fn(),
  continueQueue: vi.fn(),
}));
vi.mock("@/api/turn", () => ({ resumeTurn: mocks.resumeTurn, cancelTurn: mocks.cancelTurn }));
vi.mock("@/api/skill", () => ({ listAccessibleSkills: mocks.skills }));
vi.mock("@/api/agent-run", () => ({
  IDLE_QUEUE_STATE: {
    status: "idle",
    paused_reason: null,
    blocking_run_id: null,
    can_continue: false,
  },
  createAgentRun: mocks.createRun,
  consumeAgentRunStream: mocks.consumeStream,
  buildAgentRunStreamUrl: vi.fn(),
  cancelAgentRun: mocks.cancelRun,
  resumeAgentRun: mocks.resumeRun,
  cancelQueuedAgentRunRequest: mocks.cancelQueued,
  steerQueuedAgentRunRequest: mocks.steerQueued,
  continueThreadQueue: mocks.continueQueue,
}));

afterEach(() => { cleanup(); vi.clearAllMocks(); });

it("sends explicit tool trust only for new turns and routes a streamed approval to its waitpoint", async () => {
  const request = {
    query: "hello", agentId: "leader", threadId: "t", attachmentFileIds: [], toolApprovalMode: "always_trust" as const,
  };
  mocks.createRun.mockResolvedValue({ run_id: "r", thread_id: "t", status: "pending", stream_url: "/events" });
  mocks.consumeStream.mockImplementationOnce(async (_url, _signal, callback) => {
    await callback({
      type: "agent.session.turn.interaction.required", run_id: "r", name: "tool_approval",
      created_by_run_id: "r", interrupt_id: "approval",
      questions: [{ question_id: "q", tool_name: "execute", question: "{}", options: [{ label: "批准", value: "approve" }] }],
    });
    return { type: "agent.session.turn.interrupted", run_id: "r", status: "interrupted" };
  });
  const { result } = renderHook(() => useAgentRun());
  await act(async () => {
    await result.current.createRun({ ...request, dispatchPolicy: "steer" });
    await result.current.createRun(request);
    await result.current.consumeRunStream(new AbortController().signal, vi.fn());
  });
  expect(mocks.createRun.mock.calls[0].at(-1)).not.toHaveProperty("tool_approval_mode");
  expect(mocks.createRun.mock.calls[1].at(-1)).toMatchObject({ tool_approval_mode: "always_trust" });
  expect(result.current.state.pendingInteraction).toMatchObject({ name: "tool_approval", created_by_run_id: "r" });
  expect(result.current.state.waitpointId).toBe("approval");
});

it("sends only current agent slugs and deduplicates explicit skill mentions", async () => {
  mocks.skills.mockResolvedValueOnce([{ slug: "demo", description: "private" }, { slug: "shared" }]);
  mocks.createRun.mockResolvedValue({ run_id: null });
  const { result } = renderHook(() => useAgentRun());
  const request = {
    query: '@skill:demo @skill:"demo" @file:shared @skill:../bad',
    agentId: "leader", threadId: "t", attachmentFileIds: [],
  };
  await act(async () => { await result.current.createRun(request); });
  expect(mocks.skills).toHaveBeenCalledWith("leader", expect.any(AbortSignal));
  expect(mocks.createRun.mock.calls[0].at(-1)).toEqual({ skills: ["demo", "shared"], preload_skills: ["demo"] });
  await act(async () => { await result.current.createRun({ ...request, agentId: "other", query: "hello" }); });
  expect(mocks.createRun.mock.calls[1].at(-1)).toEqual({ skills: [] });
  mocks.skills.mockRejectedValueOnce(new Error("offline"));
  await act(async () => { await result.current.createRun({ ...request, query: "hello" }); });
  expect(mocks.createRun.mock.calls[2].at(-1)).toEqual({});
});

it("keeps Run and AskHuman state while forwarding process and terminal events to the message consumer", async () => {
  const event = (type: AgentRunStreamEvent["type"], fields: Record<string, unknown> = {}): AgentRunStreamEvent => ({
    id: type, scope: "agent_run", type, run_id: "run-1", thread_id: "thread-1",
    created_at: null, ...fields,
  });
  const status = event("agent.session.turn.started", { status: "running" });
  const tool = event("agent.session.turn.tool.started", { tool_call_id: "call-1" });
  const interaction = event("agent.session.turn.interaction.required", {
    name: "ask_user", created_by_run_id: "run-1",
    questions: [{ question_id: "choice", question: "Continue?", options: [{ label: "Yes", value: "yes" }] }],
  });
  const end = event("agent.session.turn.interrupted", { status: "interrupted" }) as AgentRunEndEvent;
  mocks.createRun.mockResolvedValue({ run_id: "run-1", thread_id: "thread-1", status: "pending", stream_url: "/events" });
  mocks.consumeStream.mockImplementation(async (_url, _signal, callback) => {
    for (const item of [status, tool, interaction]) await callback(item);
    return end;
  });
  const { result } = renderHook(() => useAgentRun());
  const consumeMessage = vi.fn();
  await act(async () => {
    await result.current.createRun({ query: "hello", agentId: "leader", threadId: "thread-1", attachmentFileIds: [] });
    await result.current.consumeRunStream(new AbortController().signal, consumeMessage);
  });
  expect(consumeMessage.mock.calls.map(([item]) => item)).toEqual([status, tool, interaction, end]);
  expect(result.current.state.runStatus).toBe("interrupted");
  expect(result.current.state.streamUrl).toBeNull();
  expect(result.current.state.pendingInteraction).toMatchObject({ name: "ask_user", created_by_run_id: "run-1" });
});

it("routes ask_user to pending interaction while preserving preceding text without a duplicate tool card", async () => {
  const event = (type: AgentRunStreamEvent["type"], fields: Record<string, unknown> = {}): AgentRunStreamEvent => ({
    id: type, scope: "agent_run", type, run_id: "run-1", thread_id: "thread-1",
    created_at: null, ...fields,
  });
  const questions = [{ question_id: "choice", question: "Continue?", options: [{ label: "Yes", value: "yes" }] }];
  const end = event("agent.session.turn.interrupted", { status: "interrupted" }) as AgentRunEndEvent;
  mocks.createRun.mockResolvedValue({ run_id: "run-1", thread_id: "thread-1", status: "pending", stream_url: "/events" });
  mocks.consumeStream.mockImplementation(async (_url, _signal, callback) => {
    for (const item of [
      event("agent.session.turn.output_text.delta", { message_id: "before", delta: "Please confirm." }),
      event("agent.session.turn.tool.started", { tool_call_id: "ask-1", tool_name: "ask_user", input: { questions } }),
      event("agent.session.turn.tool.error", { tool_call_id: "ask-1", message: "GraphInterrupt" }),
      event("agent.session.turn.interaction.required", { name: "ask_user", created_by_run_id: "run-1", questions }),
    ]) await callback(item);
    return end;
  });
  const { result } = renderHook(() => ({ run: useAgentRun(), thread: useThread() }));
  await act(async () => {
    await result.current.run.createRun({ query: "hello", agentId: "leader", threadId: "thread-1", attachmentFileIds: [] });
    await result.current.run.consumeRunStream(new AbortController().signal, (item) => result.current.thread.applyRunMessageEvent(item, "run-1"));
  });
  expect(result.current.run.state.pendingInteraction).toEqual({ name: "ask_user", created_by_run_id: "run-1", questions });
  expect(result.current.run.state.runStatus).toBe("interrupted");
  expect(result.current.thread.state.messages).toHaveLength(1);
  expect(result.current.thread.state.messages[0].payload.event).toMatchObject({ content: "Please confirm." });
});

it("does not let a late cancel response overwrite an SSE terminal state", async () => {
  let resolveCancel!: (value: {
    run_id: string;
    thread_id: string;
    agent_id: string;
    status: string;
  }) => void;
  mocks.createRun.mockResolvedValue({
    run_id: "run-1",
    thread_id: "thread-1",
    status: "running",
    stream_url: "/events",
  });
  mocks.cancelRun.mockReturnValue(new Promise((resolve) => {
    resolveCancel = resolve;
  }));
  mocks.consumeStream.mockResolvedValue({
    id: "end",
    scope: "agent_run",
    type: "agent.session.turn.completed",
    run_id: "run-1",
    thread_id: "thread-1",
    created_at: null,
    status: "completed",
  } satisfies AgentRunEndEvent);
  const { result } = renderHook(() => useAgentRun());

  await act(async () => {
    await result.current.createRun({
      query: "hello",
      agentId: "leader",
      threadId: "thread-1",
      attachmentFileIds: [],
    });
  });
  let cancellation!: Promise<void>;
  act(() => {
    cancellation = result.current.cancelCurrentRun();
  });
  await act(async () => {
    await result.current.consumeRunStream(
      new AbortController().signal,
      vi.fn(),
    );
  });
  expect(result.current.state.runStatus).toBe("completed");

  await act(async () => {
    resolveCancel({
      run_id: "run-1",
      thread_id: "thread-1",
      agent_id: "leader",
      status: "cancel_requested",
    });
    await cancellation;
  });
  expect(result.current.state.runStatus).toBe("completed");
  expect(result.current.state.streamUrl).toBeNull();
  expect(result.current.state.cancelling).toBe(false);
});

const start = "2026-10-18T00:00:00Z";
const detail: ThreadDetailResponse = {
  thread: {
    thread_id: "thread",
    title: "Thread",
    project_id: null,
    pinned: false,
    pinned_at: null,
    agent_id: "LeaderAgent",
    metadata: {},
    created_at: start,
    updated_at: start,
  },
  messages: [],
  active_run: {
    run_id: "old-run",
    run_type: "chat",
    status: "running",
    started_at: start,
    finished_at: null,
    created_by_run_id: null,
    metadata: {},
  },
  pending_interaction: null,
  next_before_message_id: null,
};

it("restores the explicit Turn even if the active projection and message page are stale", () => {
  const { result } = renderHook(() => useAgentRun());
  const current = {
    ...detail.active_run!, run_id: "result", turn_id: "turn", status: "completed",
    started_at: "2026-10-18T00:01:00Z",
  };
  act(() => {
    const active = result.current.restoreRunFromThread({
      ...detail,
      thread: {
        ...detail.thread,
        current_turn: {
          id: "turn", status: "completed", created_at: start, started_at: start,
          completed_at: "2026-10-18T00:02:00Z", current_run_id: "result", current_run: current,
          result_run_id: "result", waitpoint: null, cancellation_pending: false,
        },
      },
    });
    expect(active).toBeNull();
  });
  expect(result.current.state).toMatchObject({
    runId: "result", runStatus: "completed", startedAt: Date.parse(start), streamUrl: null,
  });
});

it("targets a specific waitpoint and keeps the Turn start across resume and cancellation", async () => {
  const { result } = renderHook(() => useAgentRun());
  const target = { threadId: "thread", turnId: "turn" };
  act(() => result.current.restoreRunFromThread({
    ...detail,
    active_run: null,
    thread: {
      ...detail.thread,
      current_turn: {
        id: "turn", status: "requires_action", created_at: start, started_at: start,
        current_run_id: "old-run", completed_at: null, result_run_id: null,
        current_run: { ...detail.active_run!, turn_id: "turn", status: "interrupted" },
        waitpoint: { id: "ask", run_id: "old-run", kind: "human" }, cancellation_pending: false,
      },
    },
    pending_interaction: { name: "ask_user", created_by_run_id: "old-run", questions: [] },
  }));
  mocks.resumeTurn.mockResolvedValue({
    run_id: "new", turn_id: "turn", thread_id: "thread", status: "pending", run_type: "resume",
  });
  mocks.cancelTurn.mockResolvedValue({ status: "cancel_requested" });
  const answers = { q: "yes" };
  await act(async () => {
    await result.current.resumeRun("old-run", {
      thread_id: "thread", request_id: "request", answers,
    });
    await result.current.cancelCurrentRun();
  });
  expect(mocks.resumeTurn).toHaveBeenCalledWith(target, {
    expected_run_id: "old-run", waitpoint_id: "ask", request_id: "request", answers,
  });
  expect(mocks.cancelTurn).toHaveBeenCalledWith(target, "new");
  expect(result.current.state.startedAt).toBe(Date.parse(start));
  expect(mocks.resumeRun).not.toHaveBeenCalled();
});

it.each(["create", "resume"])(
  "clears the old Run's start when a new %s Run is accepted",
  async (kind) => {
    const { result } = renderHook(() => useAgentRun());
    act(() => result.current.restoreRunFromThread(detail));
    expect(result.current.state.startedAt).toBe(Date.parse(start));
    const response = {
      run_id: "new-run",
      status: "pending",
      stream_url: "/runs/new-run/events",
    };
    mocks.createRun.mockResolvedValue(response);
    mocks.resumeRun.mockResolvedValue(response);
    await act(async () => {
      if (kind === "create") {
        await result.current.createRun({
          query: "Hello",
          agentId: "LeaderAgent",
          threadId: "thread",
          attachmentFileIds: [],
        });
      } else {
        await result.current.resumeRun("old-run", {
          thread_id: "thread", request_id: "request", answers: { question: "answer" },
        });
      }
    });
    expect(result.current.state.runId).toBe("new-run");
    expect(result.current.state.startedAt).toBeNull();
  },
);

it("preserves a known start when same-run metadata lacks it, but clears on another run", () => {
  const { result } = renderHook(() => useAgentRun());
  act(() => result.current.restoreRunFromThread(detail));
  act(() =>
    result.current.restoreRunFromThread({
      ...detail,
      active_run: { ...detail.active_run!, started_at: "invalid" },
    }),
  );
  expect(result.current.state.startedAt).toBe(Date.parse(start));
  act(() =>
    result.current.restoreRunFromThread({
      ...detail,
      active_run: {
        ...detail.active_run!,
        run_id: "other-run",
        started_at: null,
      },
    }),
  );
  expect(result.current.state.startedAt).toBeNull();
});

it.each(["enqueue", "steer"] as const)("keeps the active stream when a busy %s request is queued", async (policy) => {
  const { result } = renderHook(() => useAgentRun());
  act(() => result.current.restoreRunFromThread(detail));
  mocks.createRun.mockResolvedValue({ run_id: null, status: "queued", dispatch_policy: policy, request_id: "q", queue_position: 1, stream_url: null });
  await act(async () => {
    await result.current.createRun({ query: "next", agentId: "LeaderAgent", threadId: "thread", attachmentFileIds: [], dispatchPolicy: policy });
  });
  expect(result.current.state.runId).toBe("old-run");
  expect(result.current.state.runStatus).toBe("running");
  expect(mocks.createRun).toHaveBeenLastCalledWith("next", "thread", [], undefined, policy, expect.any(String), { skills: [] });
});

it("reuses a receipt key until the submission has a response", async () => {
  const { result } = renderHook(() => useAgentRun());
  const input = { query: "retry", agentId: "writer", threadId: "t", attachmentFileIds: ["file"] };
  mocks.createRun.mockRejectedValueOnce(new TypeError("offline"))
    .mockResolvedValue({ run_id: null, status: "queued" });
  await expect(result.current.createRun(input)).rejects.toThrow("offline");
  await result.current.createRun(input);
  await result.current.createRun(input);
  const [failed, retried, fresh] = mocks.createRun.mock.calls.slice(-3).map((args) => args[5]);
  expect(failed).toBeTruthy();
  expect(retried).toEqual(failed);
  expect(fresh).not.toEqual(retried);
});

it("allows steering an active collaboration run only when bound to a turn", () => {
  const { result } = renderHook(() => useAgentRun());
  const active = { ...detail.active_run!, run_type: "subagent" };
  act(() => result.current.restoreRunFromThread({ ...detail, active_run: active }));
  expect(result.current.isSteerable()).toBe(false);
  act(() => result.current.restoreRunFromThread({ ...detail, active_run: { ...active, turn_id: "turn" } }));
  expect(result.current.isSteerable()).toBe(true);
});

it("restores, updates, steers, continues paused queue, and evaluates isSteerable", async () => {
  const queued = [
    { request_id: "req-1", dispatch_policy: "enqueue", model_spec: "provider:model", queue_seq: 1, content: "Queued item", created_at: start },
  ];
  const { result } = renderHook(() => useAgentRun());
  act(() => result.current.restoreRunFromThread({ ...detail, queued_requests: queued }));
  expect(result.current.state.queuedRequests).toEqual(queued);
  expect(result.current.isSteerable()).toBe(true);

  act(() =>
    result.current.restoreRunFromThread({
      ...detail,
      active_run: { ...detail.active_run!, run_type: "resume" },
      queued_requests: queued,
    }),
  );
  expect(result.current.isSteerable()).toBe(false);

  act(() => result.current.restoreRunFromThread({ ...detail, queued_requests: queued }));
  act(() => result.current.setQueuedRequests((items) => items.filter((item) => item.request_id !== "req-1")));
  expect(result.current.state.queuedRequests).toEqual([]);

  mocks.steerQueued.mockResolvedValueOnce({
    run_id: null, thread_id: "thread", status: "queued", dispatch_policy: "steer",
    request_id: "req-1", queue_position: 1, steering_run_id: "old-run", stream_url: null,
  });
  await act(async () => {
    await result.current.steerQueuedRequest("thread", "req-1");
  });
  expect(result.current.state.runId).toBe("old-run");
  expect(result.current.state.runStatus).toBe("running");

  mocks.continueQueue.mockResolvedValueOnce({
    run_id: "continued-run", thread_id: "thread", status: "pending",
    request_id: "req-1", model_spec: "provider:model", stream_url: "/runs/continued-run/events",
  });
  await act(async () => {
    await result.current.continueQueue("thread");
  });
  expect(mocks.continueQueue).toHaveBeenCalledWith("thread");
  expect(result.current.state.runId).toBe("continued-run");
  expect(result.current.state.runType).toBe("chat");
  expect(result.current.state.streamUrl).toBe("/runs/continued-run/events");
  expect(result.current.state.continuingQueue).toBe(false);
});
