import { beforeEach, expect, it, vi } from "vitest"

import { getInputReceipt } from "@/api/agent-session"
import { createThread } from "@/api/thread"
import { cancelTurn, resumeTurn } from "@/api/turn"
import { apiClient } from "@/api/client"
import {
  cancelQueuedAgentRunRequest,
  consumeAgentRunRequestStream,
  consumeAgentRunStream,
  continueThreadQueue,
  createAgentRun,
  getAgentRunRequest,
  getThreadQueueSnapshot,
  resumeAgentRun,
  steerQueuedAgentRunRequest,
} from "@/api/agent-run"
import type { ResumeAnswer, AgentRunRequestStreamEvent } from "@/api/agent-run"

vi.mock("@/api/client", () => ({
  apiClient: { apiGet: vi.fn(), apiPost: vi.fn(), apiDelete: vi.fn(), apiFetch: vi.fn() },
}))
vi.mock("@/i18n", () => ({ default: { t: (value: string) => value } }))

beforeEach(() => vi.clearAllMocks())

const keyedOptions = { requiresAuth: true, headers: { "Idempotency-Key": expect.any(String) } }

const session = "/api/v1/agents/sessions/thread-1"
const events = session + "/events"

it("scopes receipt lookup and turn controls to the session and uses the original key", async () => {
  const options = { requiresAuth: true, headers: { "Idempotency-Key": "key" } }
  await createAgentRun("hi", "thread-1", [], undefined, "enqueue", "key")
  expect(apiClient.apiPost).toHaveBeenCalledWith(events, expect.any(Object), options)
  await getInputReceipt("thread-1", "a/b")
  expect(apiClient.apiGet).toHaveBeenCalledWith(session + "/receipt?idempotency_key=a%2Fb", { requiresAuth: true })
  const target = { threadId: "thread 1", turnId: "turn" }
  const path = "/api/v1/agents/sessions/thread%201/events"
  await resumeTurn(target, { expected_run_id: "run", waitpoint_id: "ask", request_id: "key", answers: { q: "yes" } })
  expect(apiClient.apiPost).toHaveBeenLastCalledWith(path, { events: [{
    type: "agent.session.input.resume", expected_run_id: "run", waitpoint_id: "ask", turn_id: "turn",
    response: { type: "answer", answers: { q: "yes" } },
  }] }, options)
  await cancelTurn(target, "run", "stop")
  expect(apiClient.apiPost).toHaveBeenLastCalledWith(path, { events: [{
    type: "agent.session.input.cancel", turn_id: "turn", expected_run_id: "run",
  }] }, { requiresAuth: true, headers: { "Idempotency-Key": "stop" } })
})

it("submits a typed message and omits model overrides on steer", async () => {
  for (const policy of ["enqueue", "reject", "steer"] as const) {
    await createAgentRun("Analyze", "thread-1", ["file-1"], "provider:model", policy)
    expect(apiClient.apiPost).toHaveBeenLastCalledWith(events, { events: [{
      type: "agent.session.input.message",
      input: [{ role: "user", content: [{ type: "input_text", text: "Analyze" }] }],
      options: {
        mode: policy === "enqueue" ? "follow_up" : policy,
        attachment_file_ids: ["file-1"],
        ...(policy === "steer" ? {} : { model: "provider:model" }),
      },
    }] }, keyedOptions)
  }
})

it("keeps explicit skill selections in the message options", async () => {
  const selection = { skills: ["report", "table"], preload_skills: ["report"] }
  await createAgentRun("@skill:report", "thread-1", [], undefined, "steer", "key", selection)
  expect(apiClient.apiPost).toHaveBeenCalledWith(events, { events: [
    expect.objectContaining({ options: { mode: "steer", attachment_file_ids: [], ...selection } }),
  ] }, keyedOptions)
})

it("resumes an old ungrouped run through the event endpoint", async () => {
  const request: ResumeAnswer = {
    thread_id: "thread-1", request_id: "key", answers: { q: "yes" },
  }
  await resumeAgentRun("parent-run", request)
  expect(apiClient.apiPost).toHaveBeenCalledWith(events, { events: [{
    type: "agent.session.input.resume", expected_run_id: "parent-run", response: { type: "answer", answers: { q: "yes" } },
  }] }, { requiresAuth: true, headers: { "Idempotency-Key": "key" } })
})

it("retries lost session and event responses with the original body and key", async () => {
  for (const submit of [() => createThread("leader"), () => createAgentRun("hi", "thread-1", [])]) {
    const post = vi.mocked(apiClient.apiPost)
    post.mockClear().mockRejectedValueOnce(new TypeError("offline")).mockResolvedValueOnce({})
    await submit()
    expect(post).toHaveBeenCalledTimes(2)
    expect(post.mock.calls[0][2]).toEqual(keyedOptions)
    expect(post.mock.calls[1]).toEqual(post.mock.calls[0])
    post.mockClear().mockRejectedValueOnce(new Error("conflict"))
    await expect(submit()).rejects.toThrow("conflict")
    expect(post).toHaveBeenCalledTimes(1)
  }
})

it("addresses queue commands and input reads in the selected session", async () => {
  await cancelQueuedAgentRunRequest("thread-1", "req-1")
  expect(apiClient.apiPost).toHaveBeenLastCalledWith(events, {
    events: [{ type: "agent.session.input.cancel_input", input_id: "req-1" }],
  }, keyedOptions)
  await steerQueuedAgentRunRequest("thread-1", "req-2")
  expect(apiClient.apiPost).toHaveBeenLastCalledWith(events, {
    events: [{ type: "agent.session.input.promote", input_id: "req-2" }],
  }, keyedOptions)
  await getThreadQueueSnapshot("thread-1")
  expect(apiClient.apiGet).toHaveBeenCalledWith(session + "/queue", { requiresAuth: true })
  await continueThreadQueue("thread-1")
  expect(apiClient.apiPost).toHaveBeenLastCalledWith(events, { events: [{ type: "agent.session.input.continue" }] }, keyedOptions)
  const requestController = new AbortController()
  await getAgentRunRequest("thread-1", "req-3", requestController.signal)
  expect(apiClient.apiGet).toHaveBeenCalledWith(session + "/inputs/req-3", {
    requiresAuth: true, signal: requestController.signal,
  })
})

it("streams explicit session events across chunks and resumes at the given cursor", async () => {
  const frame = (id: string, type: string, fields: Record<string, unknown>) =>
    `id: ${id}\nevent: ${type}\ndata: ${JSON.stringify({ type, run_id: "r", ...fields })}\n\n`
  const source = frame("2-0", "agent.session.turn.reasoning.delta", { message_id: "m", delta: "检查" })
    + frame("3-0", "agent.session.turn.output_text.delta", { message_id: "m", delta: "答案" })
    + frame("4-0", "agent.session.turn.completed", { status: "completed" })
  const bytes = new TextEncoder().encode(source)
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (let index = 0; index < bytes.length; index += 7) controller.enqueue(bytes.slice(index, index + 7))
      controller.close()
    },
  })
  vi.mocked(apiClient.apiFetch).mockResolvedValueOnce({ body } as Response)
  const seen: unknown[] = []
  const end = await consumeAgentRunStream("/events", new AbortController().signal, event => {
    seen.push([event.type, event.delta, event.id])
  }, "1-0")
  expect(apiClient.apiFetch).toHaveBeenCalledWith("/events", expect.objectContaining({
    headers: { "Last-Event-ID": "1-0" },
  }))
  expect(seen).toEqual([
    ["agent.session.turn.reasoning.delta", "检查", "2-0"],
    ["agent.session.turn.output_text.delta", "答案", "3-0"],
  ])
  expect(end).toMatchObject({ type: "agent.session.turn.completed", status: "completed", id: "4-0" })
})

it("parses Request SSE frames, skips heartbeat comments, and stops on terminal events", async () => {
  const encoder = new TextEncoder()
  const chunks = [
    ": ping\n\n",
    'event: queued\ndata: {"request_id":"req-1","thread_id":"t-1","status":"queued","position":2}\n\n',
    'event: run_created\ndata: {"request_id":"req-1","thread_id":"t-1","status":"dispatched","run_id":"run-9","stream_url":"/api/v1/agents/sessions/t-1/events?run_id=run-9"}\n\n',
  ]
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk))
      controller.close()
    },
  })
  vi.mocked(apiClient.apiFetch).mockResolvedValueOnce({ body } as Response)

  const received: AgentRunRequestStreamEvent[] = []
  const terminal = await consumeAgentRunRequestStream(
    "t-1", "req-1",
    new AbortController().signal,
    (event) => {
      received.push(event)
    },
  )

  expect(apiClient.apiFetch).toHaveBeenCalledWith(
    "/api/v1/agents/sessions/t-1/events?input_id=req-1",
    expect.objectContaining({ method: "GET", requiresAuth: true, cache: "no-store" }),
  )
  expect(received).toEqual([
    { event: "queued", request_id: "req-1", thread_id: "t-1", status: "queued", position: 2 },
    {
      event: "run_created",
      request_id: "req-1",
      thread_id: "t-1",
      status: "dispatched",
      run_id: "run-9",
      stream_url: "/api/v1/agents/sessions/t-1/events?run_id=run-9",
    },
  ])
  expect(terminal).toEqual(received[1])
})

it("sets a knowledge scope only on explicit selection when creating a session", async () => {
  await createThread("leader", "deepseek:deepseek-flash", "project-1", "my-key", ["a", "b"])
  expect(apiClient.apiPost).toHaveBeenCalledWith("/api/v1/agents/sessions", {
    agent_id: "leader", project_id: "project-1",
    config_snapshot: { model_spec: "deepseek:deepseek-flash" },
    metadata: { knowledge_base_ids: ["a", "b"] },
  }, { requiresAuth: true, headers: { "Idempotency-Key": "my-key" } })
  await createThread("leader", undefined, undefined, undefined, [])
  expect(apiClient.apiPost).toHaveBeenLastCalledWith("/api/v1/agents/sessions", { agent_id: "leader", metadata: {} }, keyedOptions)
})
