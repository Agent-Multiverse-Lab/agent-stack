import { isAgentRunEndType, isAgentSessionEventType, type AgentRunEndType, type AgentSessionEventType } from "./agent-session-events"
import { apiClient } from "@/api/client"
import { AgentSessionCommandType, sendSessionEvent, sessionPath } from "@/api/agent-session"
import i18n from "@/i18n"

export interface ThreadRunMetadataResponse {
  run_id: string
  turn_id?: string | null
  run_type: string
  status: string
  created_by_run_id: string | null
  model_spec?: string | null
  metadata: Record<string, unknown>
  started_at: string | null
  finished_at: string | null
}

export interface HumanQuestionResponse {
  question_id: string
  question: string
  tool_name?: string
  options: { label: string; value: string }[]
}

export interface InteractionRequiredResponse {
  name: "ask_user" | "tool_approval"
  created_by_run_id: string
  questions: HumanQuestionResponse[]
}

export type ToolApprovalMode = "default" | "always_trust"
export type DispatchPolicy = "enqueue" | "reject" | "steer"
export type QueueStateStatus = "idle" | "running" | "interrupted" | "paused" | "ready"

export interface QueueStateResponse {
  status: QueueStateStatus
  paused_reason: "failed" | "cancelled" | null
  blocking_run_id: string | null
  can_continue: boolean
}

export const IDLE_QUEUE_STATE: QueueStateResponse = Object.freeze({
  status: "idle",
  paused_reason: null,
  blocking_run_id: null,
  can_continue: false,
})

export interface ResumeAnswer {
  thread_id: string
  request_id: string
  answers: Record<string, string>
}

export interface AgentRunCreateResponse {
  run_id: string
  turn_id?: string | null
  thread_id: string
  status: string
  request_id: string | null
  model_spec: string | null
  stream_url: string
}

export interface QueuedAgentRunResponse {
  run_id: null
  thread_id: string
  status: "queued"
  dispatch_policy: "enqueue" | "steer"
  request_id: string
  model_spec: string | null
  queue_position: number
  steering_run_id: string | null
  stream_url: null
  request_events_url?: string | null
}

export interface RejectedAgentRunResponse {
  run_id: null
  thread_id: string
  status: "rejected"
  dispatch_policy: "reject"
  request_id: string
  model_spec: null
  queue_position: 0
  steering_run_id: null
  stream_url: null
  request_events_url: null
  error: string | null
}

export interface AgentRunRequestViewResponse {
  request_id: string
  thread_id: string
  agent_id: string
  dispatch_policy: string
  status: string
  queue_seq: number | null
  queue_position: number | null
  model_spec: string | null
  content: string
  run_id: string | null
  stream_url: string | null
  request_events_url: string | null
  error: string | null
  created_at: string
  dispatched_at: string | null
  updated_at: string
}

export interface ThreadQueueSnapshotResponse {
  requests: AgentRunRequestViewResponse[]
  queue: QueueStateResponse
}

export interface CancelledAgentRunRequestResponse {
  request_id: string
  status: "cancelled" | "rejected" | "failed"
}

export interface AgentRunResumeResponse extends AgentRunCreateResponse {
  run_type: "resume"
  created_by_run_id: string
}

export interface AgentRunCancelResponse {
  run_id: string
  thread_id: string
  agent_id: string
  status: string
}

export interface AgentRunStreamEvent extends Record<string, unknown> {
  id: string
  scope: "agent_run"
  type: AgentSessionEventType
  run_id: string
  thread_id: string | null
  created_at: string | null
}

export type AgentRunRequestStreamEvent =
  | {
      event: "queued"
      request_id: string
      thread_id: string
      status: "queued"
      position: number
    }
  | {
      event: "run_created"
      request_id: string
      thread_id: string
      status: "dispatched"
      run_id: string | null
      stream_url: string | null
    }
  | {
      event: "cancelled" | "rejected" | "failed"
      request_id: string
      thread_id: string
      status: "cancelled" | "rejected" | "failed"
      error?: string
    }
  | {
      event: "error"
      request_id: string
      message: string
    }

export interface AgentRunEndEvent extends AgentRunStreamEvent {
  type: AgentRunEndType
  status: "completed" | "failed" | "cancelled" | "interrupted" | "yielded"
  next_run_id?: string | null
  error?: string
}

export const createAgentRun = (
  query: string,
  threadId: string,
  attachmentFileIds: string[],
  modelSpec?: string,
  dispatchPolicy: DispatchPolicy = "enqueue",
  idempotencyKey?: string,
  selection?: { skills?: string[]; preload_skills?: string[]; tool_approval_mode?: ToolApprovalMode },
) =>
  sendSessionEvent<AgentRunCreateResponse | QueuedAgentRunResponse | RejectedAgentRunResponse>(
    threadId,
    {
      type: AgentSessionCommandType.MESSAGE,
      input: [{ role: "user", content: query ? [{ type: "input_text", text: query }] : [] }],
      options: {
        mode: dispatchPolicy === "enqueue" ? "follow_up" : dispatchPolicy,
        attachment_file_ids: attachmentFileIds,
        ...(modelSpec && dispatchPolicy !== "steer" ? { model: modelSpec } : {}),
        ...selection,
      },
    },
    idempotencyKey,
  )

export const buildAgentRunStreamUrl = (runId: string, threadId: string) =>
  `${sessionPath(threadId)}/events?run_id=${encodeURIComponent(runId)}`

export const buildAgentRunRequestStreamUrl = (threadId: string, requestId: string) =>
  `${sessionPath(threadId)}/events?input_id=${encodeURIComponent(requestId)}`

export const resumeAgentRun = (createdByRunId: string, request: ResumeAnswer) =>
  sendSessionEvent<AgentRunResumeResponse>(request.thread_id, {
    type: AgentSessionCommandType.RESUME,
    expected_run_id: createdByRunId,
    response: { type: "answer", answers: request.answers },
  }, request.request_id)


/**
 * 解析完整 SSE 数据块并提取事件 ID；缺少 data 或 type 时返回 null，非法 JSON 抛出异常。
 */
const readSSEBlock = (block: string): AgentRunStreamEvent | null => {
  const lines = block.split(/\r?\n/)
  const data = lines
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).trimStart())
    .join("\n")
  if (!data) return null

  const event = JSON.parse(data) as unknown
  if (
    typeof event !== "object" ||
    event === null ||
    !isAgentSessionEventType((event as { type?: unknown }).type)
  ) {
    return null
  }

  const idLine = lines.find((line) => line.startsWith("id:"))
  return {
    ...event,
    id: idLine ? idLine.slice(3).trimStart() : "",
  } as AgentRunStreamEvent
}

/**
 * 解析 Request SSE 帧（event + data）；心跳注释或缺少 data 时返回 null。
 */
const readRequestSSEBlock = (block: string): AgentRunRequestStreamEvent | null => {
  const lines = block.split(/\r?\n/)
  const data = lines
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).trimStart())
    .join("\n")
  if (!data) return null

  const eventLine = lines.find((line) => line.startsWith("event:"))
  const eventName = eventLine ? eventLine.slice(6).trim() : ""
  if (!eventName) return null

  const parsed = JSON.parse(data) as Record<string, unknown>
  if (typeof parsed !== "object" || parsed === null) return null

  return {
    ...parsed,
    event: eventName,
  } as AgentRunRequestStreamEvent
}

/**
 * 读取 Run 的 SSE 响应，将网络分块拼成完整事件后逐条处理。
 */
export const consumeAgentRunStream = async (
  streamUrl: string,
  signal: AbortSignal,
  onEvent?: (event: AgentRunStreamEvent) => void | Promise<void>,
  lastEventId?: string,
): Promise<AgentRunEndEvent> => {
  const response = await apiClient.apiFetch(streamUrl, {
    ...(lastEventId ? { headers: { "Last-Event-ID": lastEventId } } : {}),
    requiresAuth: true,
    method: "GET",
    cache: "no-store",
    signal,
  })
  if (!response.body) throw new Error(i18n.t("Agent Run event stream is unreadable"))

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""
  try {
    while (true) {
      const { done, value } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })

      let separator = buffer.match(/\r?\n\r?\n/)
      while (separator?.index !== undefined) {
        const block = buffer.slice(0, separator.index)
        buffer = buffer.slice(separator.index + separator[0].length)
        const event = readSSEBlock(block)
        if (event && isAgentRunEndType(event.type)) return event as AgentRunEndEvent
        if (event) await onEvent?.(event)
        separator = buffer.match(/\r?\n\r?\n/)
      }

      if (done) break
    }
  } finally {
    reader.releaseLock()
  }
  throw new Error(i18n.t("Agent Run event stream ended before a terminal status"))
}

const REQUEST_TERMINAL_EVENTS = new Set([
  "run_created",
  "cancelled",
  "rejected",
  "failed",
  "error",
])

/**
 * 订阅等待区请求的 SSE 事件流（queued 位置变化、run_created 或终态）。
 */
export const consumeAgentRunRequestStream = async (
  threadId: string,
  requestId: string,
  signal: AbortSignal,
  onEvent?: (event: AgentRunRequestStreamEvent) => void | Promise<void>
): Promise<AgentRunRequestStreamEvent | null> => {
  const response = await apiClient.apiFetch(
    buildAgentRunRequestStreamUrl(threadId, requestId),
    {
      requiresAuth: true,
      method: "GET",
      cache: "no-store",
      signal,
    }
  )
  if (!response.body) throw new Error(i18n.t("Agent Run event stream is unreadable"))

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""
  let lastEvent: AgentRunRequestStreamEvent | null = null
  try {
    while (true) {
      const { done, value } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })

      let separator = buffer.match(/\r?\n\r?\n/)
      while (separator?.index !== undefined) {
        const block = buffer.slice(0, separator.index)
        buffer = buffer.slice(separator.index + separator[0].length)
        const event = readRequestSSEBlock(block)
        if (event) {
          lastEvent = event
          await onEvent?.(event)
          if (REQUEST_TERMINAL_EVENTS.has(event.event)) {
            return event
          }
        }
        separator = buffer.match(/\r?\n\r?\n/)
      }

      if (done) break
    }
  } finally {
    reader.releaseLock()
  }
  return lastEvent
}

export const cancelAgentRun = (threadId: string, runId: string) =>
  sendSessionEvent<AgentRunCancelResponse>(threadId, { type: AgentSessionCommandType.CANCEL, expected_run_id: runId })

export const getThreadQueueSnapshot = (threadId: string) =>
  apiClient.apiGet<ThreadQueueSnapshotResponse>(`${sessionPath(threadId)}/queue`, { requiresAuth: true })

export const continueThreadQueue = (threadId: string, key?: string) =>
  sendSessionEvent<AgentRunCreateResponse>(threadId, { type: AgentSessionCommandType.CONTINUE }, key)

export const getAgentRunRequest = (threadId: string, requestId: string, signal?: AbortSignal) =>
  apiClient.apiGet<AgentRunRequestViewResponse>(
    `${sessionPath(threadId)}/inputs/${encodeURIComponent(requestId)}`,
    { requiresAuth: true, ...(signal ? { signal } : {}) },
  )

export const cancelQueuedAgentRunRequest = (threadId: string, requestId: string, key?: string) =>
  sendSessionEvent<CancelledAgentRunRequestResponse>(threadId, {
    type: AgentSessionCommandType.CANCEL_INPUT, input_id: requestId,
  }, key)

export const steerQueuedAgentRunRequest = (threadId: string, requestId: string, key?: string) =>
  sendSessionEvent<QueuedAgentRunResponse>(threadId, {
    type: AgentSessionCommandType.PROMOTE, input_id: requestId,
  }, key)
