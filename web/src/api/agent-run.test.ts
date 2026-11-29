import { beforeEach, expect, it, vi } from "vitest"

import { apiClient } from "@/api/client"
import {
  cancelQueuedAgentRunRequest,
  createAgentRun,
  resumeAgentRun,
  steerQueuedAgentRunRequest,
} from "@/api/agent-run"
import type { AgentRunCreateRequest } from "@/api/agent-run"

vi.mock("@/api/client", () => ({
  apiClient: { apiPost: vi.fn(), apiDelete: vi.fn() },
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
})
