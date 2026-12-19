import { beforeEach, expect, it, vi } from "vitest"

import { apiClient } from "@/api/client"
import {
  cancelQueuedAgentRunRequest,
  consumeAgentRunRequestStream,
  continueThreadQueue,
  createAgentRun,
  getAgentRunRequest,
  getThreadQueueSnapshot,
  resumeAgentRun,
  steerQueuedAgentRunRequest,
} from "@/api/agent-run"
import type { AgentRunCreateRequest, AgentRunRequestStreamEvent } from "@/api/agent-run"

vi.mock("@/api/client", () => ({
  apiClient: { apiGet: vi.fn(), apiPost: vi.fn(), apiDelete: vi.fn(), apiFetch: vi.fn() },
}))
vi.mock("@/i18n", () => ({ default: { t: (value: string) => value } }))

beforeEach(() => vi.clearAllMocks())

it("sends model_spec at top level and attachments in the chat request metadata with default enqueue policy", async () => {
  await createAgentRun("Analyze", "LeaderAgent", "thread-1", ["file-1"], "provider:model")
  expect(apiClient.apiPost).toHaveBeenCalledWith(
    "/api/agent/runs",
    {
      query: "Analyze",
      dispatch_policy: "enqueue",
      agent_id: "LeaderAgent",
      thread_id: "thread-1",
      model_spec: "provider:model",
      request_metadata: {
        type: "chat",
        attachment_file_ids: ["file-1"],
      },
    },
    { requiresAuth: true },
  )

  await createAgentRun("Reject busy", "LeaderAgent", "thread-1", [], undefined, "reject")
  expect(apiClient.apiPost).toHaveBeenLastCalledWith(
    "/api/agent/runs",
    {
      query: "Reject busy",
      dispatch_policy: "reject",
      agent_id: "LeaderAgent",
      thread_id: "thread-1",
      request_metadata: {
        type: "chat",
        attachment_file_ids: [],
      },
    },
    { requiresAuth: true },
  )

  await createAgentRun("Steer busy", "LeaderAgent", "thread-1", [], undefined, "steer")
  expect(apiClient.apiPost).toHaveBeenLastCalledWith(
    "/api/agent/runs",
    expect.objectContaining({ dispatch_policy: "steer" }),
    { requiresAuth: true },
  )
})

it("keeps the explicit skill selection in chat metadata", async () => {
  const selection = { skills: ["report", "table"], preload_skills: ["report"] }
  await createAgentRun("@skill:report", "leader", "thread-1", [], undefined, "steer", selection)
  expect(apiClient.apiPost).toHaveBeenCalledWith(
    "/api/agent/runs",
    expect.objectContaining({ request_metadata: { type: "chat", attachment_file_ids: [], ...selection } }),
    { requiresAuth: true },
  )
})

it("uses the shared request for the resume endpoint", async () => {
  const request: AgentRunCreateRequest = {
    agent_id: "LeaderAgent",
    thread_id: "thread-1",
    request_metadata: {
      type: "resume",
      request_id: "resume-request-1",
      resume: { answers: { database: "postgresql" } },
    },
  }
  await resumeAgentRun("parent-run", request)
  expect(apiClient.apiPost).toHaveBeenCalledWith(
    "/api/agent/runs/parent-run/resume", request, { requiresAuth: true },
  )
})

it("cancels and steers queued requests through dedicated waiting-area endpoints", async () => {
  await cancelQueuedAgentRunRequest("req-1")
  expect(apiClient.apiDelete).toHaveBeenCalledWith(
    "/api/agent/runs/requests/req-1",
    { requiresAuth: true },
  )

  await steerQueuedAgentRunRequest("req-2")
  expect(apiClient.apiPost).toHaveBeenCalledWith(
    "/api/agent/runs/requests/req-2/steer",
    undefined,
    { requiresAuth: true },
  )

  await getThreadQueueSnapshot("thread-1")
  expect(apiClient.apiGet).toHaveBeenCalledWith(
    "/api/agent/threads/thread-1/requests",
    { requiresAuth: true },
  )

  await continueThreadQueue("thread-1")
  expect(apiClient.apiPost).toHaveBeenCalledWith(
    "/api/agent/threads/thread-1/requests/continue",
    undefined,
    { requiresAuth: true },
  )

  const requestController = new AbortController()
  await getAgentRunRequest("req-3", requestController.signal)
  expect(apiClient.apiGet).toHaveBeenCalledWith(
    "/api/agent/runs/requests/req-3",
    { requiresAuth: true, signal: requestController.signal },
  )
})

it("parses Request SSE frames, skips heartbeat comments, and stops on terminal events", async () => {
  const encoder = new TextEncoder()
  const chunks = [
    ": ping\n\n",
    'event: queued\ndata: {"request_id":"req-1","thread_id":"t-1","status":"queued","position":2}\n\n',
    'event: run_created\ndata: {"request_id":"req-1","thread_id":"t-1","status":"dispatched","run_id":"run-9","stream_url":"/api/agent/runs/run-9/events?thread_id=t-1"}\n\n',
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
    "req-1",
    new AbortController().signal,
    (event) => {
      received.push(event)
    },
  )

  expect(apiClient.apiFetch).toHaveBeenCalledWith(
    "/api/agent/runs/requests/req-1/events",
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
      stream_url: "/api/agent/runs/run-9/events?thread_id=t-1",
    },
  ])
  expect(terminal).toEqual(received[1])
})
