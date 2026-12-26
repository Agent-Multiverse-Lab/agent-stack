import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { CooperationTree, CooperationSession } from "@/api/cooperation";
import { useCooperation } from "../hooks/useCooperation";
import { CooperationQuestions } from "./CooperationQuestions";
import { CooperationSidebar } from "./CooperationSidebar";

const api = vi.hoisted(() => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiFetch: vi.fn() }));
vi.mock("@/api/client", () => ({ apiClient: api, ApiError: class extends Error {} }));
vi.mock("@/context/ModelContext", () => ({
  useModel: () => ({ models: [], loading: false, selectedModelId: "root:model", selectModel: vi.fn() }),
}));
vi.mock("@/i18n", () => ({
  default: { t: (key: string) => key },
  useTranslation: () => ({ i18n: { language: "en" }, t: (key: string, args?: { name: string }) => key.replace("{{name}}", args?.name || "") }),
}));
vi.mock("./AgentSessionMessages", () => ({
  AgentSessionMessages: ({ threadId, messages }: { threadId: string; messages: unknown[] }) =>
    <><p>History {threadId}</p><pre data-testid={threadId}>{JSON.stringify(messages)}</pre></>,
}));

function member(id: string, status = "completed"): CooperationSession {
  return {
    thread_id: id, name: id, agent_id: "leader", title: id, path: id === "root" ? "/root" : "/root/" + id,
    parent_thread_id: id === "root" ? null : "root", turn_id: "turn-" + id, run_id: "run-" + id,
    has_pending_input: false, queue_paused: false, status, waiting_for: status === "waiting" ? "human" : null,
    pending_interaction: status !== "waiting" ? null : {
      name: "ask_user", created_by_run_id: "run-" + id, waitpoint_id: "point-" + id,
      questions: [{ question_id: "color", question: "Pick " + id, options: [{ label: "Blue", value: "blue" }] }],
    },
  };
}
function Workspace({ currentId = "root" }: { currentId?: string }) {
  const tree = useCooperation(currentId, false);
  return (
    <>
      <CooperationQuestions tree={tree} showQuestion onOpen={tree.open} />
      <CooperationSidebar tree={tree} />
    </>
  );
}

const command = (id: string) => "/api/v1/agents/sessions/" + id + "/events";
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const tab = (name: string) => screen.getByRole("tab", { name });
let snapshot: CooperationTree;

beforeEach(() => {
  vi.resetAllMocks();
  snapshot = { root_thread_id: "root", sessions: [member("root"), member("writer"), member("research", "running")], stopped: false };
  api.apiGet.mockImplementation(async (path: string) => {
    if (path.endsWith("/cooperation")) return snapshot;
    const id = path.split("/").pop();
    const session = snapshot.sessions.find((item) => item.thread_id === id);
    if (!session) return [];
    const run = { run_id: session.run_id, turn_id: session.turn_id, status: session.status, run_type: "subagent" };
    return {
      thread: { thread_id: id, agent_id: session.agent_id, metadata: {} }, messages: [],
      active_run: session.status === "running" ? run : null,
      pending_interaction: session.pending_interaction,
    };
  });
  api.apiFetch.mockImplementation(async () => new Response(new ReadableStream<Uint8Array>()));
  api.apiPost.mockResolvedValue({ status: "queued", run_id: null });
});
afterEach(cleanup);

it("keeps independent drafts and targets the selected member, including a scoped cancellation", async () => {
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  fireEvent.click(button(/writer/));
  expect(await screen.findByText("History writer")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Message writer"), { target: { value: "Report" } });
  fireEvent.click(tab("Session tree"));
  fireEvent.click(button(/research/));
  await screen.findByText("History research");
  fireEvent.change(screen.getByLabelText("Message research"), { target: { value: "Search" } });
  fireEvent.click(button("Cancel response"));
  await waitFor(() => expect(api.apiPost).toHaveBeenCalledWith(command("research"), {
    events: [{ type: "agent.session.input.cancel", expected_run_id: "run-research", turn_id: "turn-research" }],
  }, expect.objectContaining({ headers: { "Idempotency-Key": expect.any(String) } })));
  fireEvent.click(tab("writer"));
  expect(screen.getByDisplayValue("Report")).toBeTruthy();
  const panel = within(screen.getByRole("complementary"));
  fireEvent.click(panel.getByRole("button", { name: "Send message" }));
  await waitFor(() => expect(api.apiPost).toHaveBeenLastCalledWith(command("writer"), {
    events: [{
      type: "agent.session.input.message", input: [{ role: "user", content: [{ type: "input_text", text: "Report" }] }],
      options: { mode: "follow_up", skills: [], attachment_file_ids: [] },
    }],
  }, expect.anything()));
  fireEvent.click(button("Close writer"));
  expect(screen.queryByRole("tab", { name: "writer" })).toBeNull();
  fireEvent.click(tab("research"));
  expect(screen.getByDisplayValue("Search")).toBeTruthy();
});

it("retries after a failed tree operation and routes stop and continue to the root", async () => {
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  api.apiPost.mockRejectedValueOnce(new Error("Not accepted"));
  fireEvent.click(button("Stop all"));
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Stop all" }));
  expect(await screen.findByRole("alert")).toBeTruthy();
  snapshot = { root_thread_id: "root", sessions: [member("root"), member("writer", "cancelled")], stopped: true };
  fireEvent.click(button("Stop all"));
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Stop all" }));
  fireEvent.click(await screen.findByRole("button", { name: "Continue all queues" }));
  await waitFor(() => expect(api.apiPost).toHaveBeenCalledTimes(3));
  expect(api.apiPost.mock.calls.slice(1).map(([path, body]) => [path, body.events[0].type])).toEqual([
    [command("root"), "agent.session.tree.stop"], [command("root"), "agent.session.tree.continue"],
  ]);
});

it("asks for confirmation before stopping all sessions and cancels cleanly", async () => {
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  fireEvent.click(button("Stop all"));
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText("Stop all sessions?")).toBeTruthy();
  expect(
    within(dialog).getByText(
      "This will stop all running sessions and pause queued requests across this collaboration tree.",
    ),
  ).toBeTruthy();
  expect(api.apiPost).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(api.apiPost).not.toHaveBeenCalled();
});

it("keeps attachments local to the selected tab and can send after the tree stopped", async () => {
  snapshot.stopped = true;
  snapshot.sessions = [member("root"), member("writer"), member("research")];
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  fireEvent.click(button(/writer/));
  await screen.findByText("History writer");
  const input = screen.getByLabelText("Message writer").closest("form")!.querySelector('input[type="file"]')!;
  const file = new File(["report"], "data.txt", { type: "text/plain" });
  api.apiPost.mockResolvedValueOnce([{
    file_id: "doc", file_name: "data.txt", content_type: "text/plain", file_size: file.size,
  }]);
  fireEvent.change(input, { target: { files: [file] } });
  await screen.findByText("data.txt");
  fireEvent.click(tab("Session tree"));
  fireEvent.click(button(/research/));
  await screen.findByText("History research");
  expect(within(screen.getByRole("tabpanel")).queryByText("data.txt")).toBeNull();
  fireEvent.click(tab("writer"));
  fireEvent.click(button("Send message"));
  await waitFor(() => expect(api.apiPost).toHaveBeenLastCalledWith(command("writer"), {
    events: [{
      type: "agent.session.input.message", input: [{ role: "user", content: [] }],
      options: { mode: "follow_up", skills: [], attachment_file_ids: ["doc"] },
    }],
  }, expect.anything()));
});

it("allows continuing the remaining paused queues after one session has restarted", async () => {
  snapshot.sessions = [member("root", "running"), { ...member("writer"), has_pending_input: true, queue_paused: true }];
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  expect(button("Stop all")).toBeTruthy();
  fireEvent.click(button("Continue all queues"));
  await waitFor(() => expect(api.apiPost).toHaveBeenCalledWith(command("root"), {
    events: [{ type: "agent.session.tree.continue" }],
  }, expect.anything()));
});

it("opens the root and siblings from another session and controls the same tree", async () => {
  render(<Workspace currentId="writer" />);
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  expect(button(/Current session/).title).toBe("/root/writer");
  fireEvent.click(screen.getByTitle("/root"));
  expect(await screen.findByText("History root")).toBeTruthy();
  fireEvent.click(tab("Session tree"));
  fireEvent.click(button(/research/));
  expect(await screen.findByText("History research")).toBeTruthy();
  fireEvent.click(tab("Session tree"));
  fireEvent.click(button("Stop all"));
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Stop all" }));
  await waitFor(() => expect(api.apiPost).toHaveBeenCalledWith(command("writer"), {
    events: [{ type: "agent.session.tree.stop" }],
  }, expect.anything()));
});

it("opens the requested pending question and keeps the other pending action available", async () => {
  snapshot.sessions = [member("root"), member("research", "waiting"), member("writer", "waiting")];
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: "/root/writer" }));
  expect(await screen.findByText("Pick writer")).toBeTruthy();
  fireEvent.click(button("/root/research"));
  expect(await screen.findByText("Pick research")).toBeTruthy();
  expect(tab("writer")).toBeTruthy();
  fireEvent.click(button("Close collaboration"));
  expect(screen.queryByRole("complementary")).toBeNull();
  expect(button("/root/writer")).toBeTruthy();
});

function liveWorkspace() {
  snapshot.sessions = [member("root"), member("writer", "running"), member("research", "running")];
  const streams: ReadableStreamDefaultController<Uint8Array>[] = [];
  api.apiFetch.mockImplementation(async () => new Response(new ReadableStream<Uint8Array>({
    start(controller) { streams.push(controller); },
  })));
  api.apiGet.mockImplementation(async (path: string) => {
    if (path.endsWith("/cooperation")) return snapshot;
    const id = path.split("/").pop();
    const current = snapshot.sessions.find((item) => item.thread_id === id);
    if (!current) return [];
    return {
      thread: { thread_id: id, agent_id: current.agent_id, metadata: {} },
      messages: current.status === "completed" ? [{ role: "assistant", content: "Saved answer" }] : [],
      active_run: current.status === "running" ? { run_id: current.run_id, status: "running", run_type: "subagent" } : null,
    };
  });
  render(<Workspace />);
  return {
    streams,
    emit: async (index: number, thread: string, id: string, fields: Record<string, unknown>) => {
      const event = { scope: "agent_run", thread_id: thread, run_id: "run-" + thread, ...fields };
      await act(async () => streams[index].enqueue(new TextEncoder().encode(
        `id: ${id}\ndata: ${JSON.stringify(event)}\n\n`,
      )));
    },
  };
}

function delta(text: string) {
  return { type: "agent.session.turn.output_text.delta", message_id: "shared-id", delta: text };
}

it("isolates simultaneous member streams and reuses them across tab and queue changes", async () => {
  const { streams, emit } = liveWorkspace();
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  expect(streams).toHaveLength(0);
  fireEvent.click(button(/writer/));
  await waitFor(() => expect(streams).toHaveLength(1));
  expect(api.apiFetch.mock.calls[0][0]).toBe(command("writer") + "?run_id=run-writer");
  fireEvent.click(tab("Session tree"));
  fireEvent.click(button(/research/));
  await waitFor(() => expect(streams).toHaveLength(2));
  await emit(0, "writer", "1-0", delta("Draft"));
  await emit(1, "research", "1-0", delta("Researching"));
  await emit(1, "writer", "1-1", delta("Wrong run"));
  await emit(1, "research", "1-2", {
    type: "agent.session.turn.tool.started", tool_call_id: "search-1", tool_name: "file_search",
  });
  await waitFor(() => expect(screen.getByTestId("research").textContent).toContain("Researching"));
  expect(screen.getByTestId("research").textContent).toContain("file_search");
  expect(screen.getByTestId("research").textContent).not.toMatch(/Wrong run|Draft/);
  fireEvent.click(tab("writer"));
  snapshot = { ...snapshot, sessions: snapshot.sessions.map((item) =>
    item.name === "writer" ? { ...item, has_pending_input: true } : item) };
  fireEvent.click(button("Refresh sessions"));
  await waitFor(() => expect(api.apiGet.mock.calls.filter(([url]) => url.endsWith("/writer"))).toHaveLength(2));
  await emit(0, "writer", "1-1", delta("ing"));
  await waitFor(() => expect(screen.getByTestId("writer").textContent).toContain("Drafting"));
  expect(streams).toHaveLength(2);
  fireEvent.click(button("Close writer"));
  expect(api.apiFetch.mock.calls[0][1].signal.aborted).toBe(true);
  expect(api.apiFetch.mock.calls[1][1].signal.aborted).toBe(false);
  fireEvent.click(button("Close collaboration"));
  expect(api.apiFetch.mock.calls[1][1].signal.aborted).toBe(true);
});

it("resumes from the last applied frame, follows a successor with a fresh cursor and reconciles history", async () => {
  const { streams, emit } = liveWorkspace();
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  fireEvent.click(button(/writer/));
  await waitFor(() => expect(streams).toHaveLength(1));
  await emit(0, "writer", "12-3", delta("First"));
  await act(async () => streams[0].error(new Error("Disconnected")));
  expect(screen.getByTestId("writer").textContent).toContain("First");
  await waitFor(() => expect(streams).toHaveLength(2), { timeout: 2500 });
  expect(api.apiFetch.mock.calls[1][1].headers).toEqual({ "Last-Event-ID": "12-3" });
  await emit(1, "writer", "12-4", delta(" part"));
  await waitFor(() => expect(screen.getByTestId("writer").textContent).toContain("First part"));
  expect(screen.queryByRole("alert")).toBeNull();
  snapshot = { ...snapshot, sessions: [member("root"), { ...member("writer", "running"), run_id: "next" }] };
  await emit(1, "writer", "12-5", { type: "agent.session.turn.yielded", status: "yielded", next_run_id: "next" });
  await waitFor(() => expect(streams).toHaveLength(3));
  expect(api.apiFetch.mock.calls[2][0]).toBe(command("writer") + "?run_id=next");
  expect(api.apiFetch.mock.calls[2][1].headers).toBeUndefined();
  snapshot = { ...snapshot, sessions: [member("root"), { ...member("writer"), run_id: "next" }] };
  await emit(2, "writer", "1-0", { type: "agent.session.turn.completed", status: "completed", run_id: "next" });
  await waitFor(() => expect(screen.getByTestId("writer").textContent).toContain("Saved answer"));
  expect(streams).toHaveLength(3);
});

it("propagates rejected and error queued SSE messages and guards handover refresh failures", async () => {
  const queued = {
    request_id: "req-1",
    dispatch_policy: "enqueue",
    queue_seq: 1,
    content: "Queued work",
    created_at: "2026-10-20T00:00:00Z",
  };
  let reqStreamController: ReadableStreamDefaultController<Uint8Array> | null = null;
  api.apiGet.mockImplementation(async (path: string) => {
    if (path.endsWith("/cooperation")) return snapshot;
    if (path.endsWith("/queue")) {
      return {
        requests: [],
        queue: { status: "idle", paused_reason: null, blocking_run_id: null, can_continue: false },
      };
    }
    const id = path.split("/").pop();
    const session = snapshot.sessions.find((item) => item.thread_id === id);
    if (!session) return [];
    return {
      thread: { thread_id: id, agent_id: session.agent_id, metadata: {} },
      messages: [],
      active_run: null,
      pending_interaction: null,
      queued_requests: id === "writer" ? [queued] : [],
      queue_state: { status: "ready", paused_reason: null, blocking_run_id: null, can_continue: false },
    };
  });
  api.apiFetch.mockImplementation(async (path: string) => {
    if (path.includes("input_id=req-1")) {
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) { reqStreamController = controller; },
      }));
    }
    return new Response(new ReadableStream<Uint8Array>());
  });

  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  fireEvent.click(button(/writer/));
  await waitFor(() => expect(reqStreamController).toBeTruthy());

  await act(async () => {
    reqStreamController!.enqueue(new TextEncoder().encode(
      `event: rejected\ndata: ${JSON.stringify({ request_id: "req-1", thread_id: "writer", status: "rejected", error: "Queue full" })}\n\n`,
    ));
  });
  expect((await screen.findByRole("alert")).textContent).toBe("Queue full");

  cleanup();
  reqStreamController = null;
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  fireEvent.click(button(/writer/));
  await waitFor(() => expect(reqStreamController).toBeTruthy());

  await act(async () => {
    reqStreamController!.enqueue(new TextEncoder().encode(
      `event: error\ndata: ${JSON.stringify({ request_id: "req-1", message: "Stream backend error" })}\n\n`,
    ));
  });
  expect((await screen.findByRole("alert")).textContent).toBe("Stream backend error");

  cleanup();
  reqStreamController = null;
  let writerGets = 0;
  api.apiGet.mockImplementation(async (path: string) => {
    if (path.endsWith("/cooperation")) return snapshot;
    if (path.endsWith("/writer")) {
      writerGets += 1;
      if (writerGets > 1) throw new Error("Handover refresh failed");
      return {
        thread: { thread_id: "writer", agent_id: "leader", metadata: {} },
        messages: [],
        active_run: null,
        pending_interaction: null,
        queued_requests: [queued],
        queue_state: { status: "ready", paused_reason: null, blocking_run_id: null, can_continue: false },
      };
    }
    return {
      requests: [],
      queue: { status: "idle", paused_reason: null, blocking_run_id: null, can_continue: false },
    };
  });
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  fireEvent.click(button(/writer/));
  await waitFor(() => expect(reqStreamController).toBeTruthy());

  await act(async () => {
    reqStreamController!.enqueue(new TextEncoder().encode(
      `event: run_created\ndata: ${JSON.stringify({ request_id: "req-1", thread_id: "writer", status: "dispatched", run_id: "run-next", stream_url: null })}\n\n`,
    ));
  });
  expect((await screen.findByRole("alert")).textContent).toBe("Handover refresh failed");
});
