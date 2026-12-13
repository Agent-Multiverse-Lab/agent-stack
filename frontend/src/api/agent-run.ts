import { apiClient } from "@/api/client"
import i18n from "@/i18n"

export interface ThreadRunMetadataResponse {
  run_id: string
  turn_id?: string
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
  options: { label: string; value: string }[]
}

export interface InteractionRequiredResponse {
  name: "ask_user"
  created_by_run_id: string
  questions: HumanQuestionResponse[]
}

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

export interface AgentRunCreateRequest {
  dispatch_policy?: DispatchPolicy
  query?: string | null
  agent_id: string
  thread_id: string
  model_spec?: string | null
  request_metadata: {
    type: "chat" | "resume"
    request_id?: string
    attachment_file_ids?: string[]
    resume?: { answers: Record<string, string> }
  }
  image_content?: string | null
}

export interface AgentRunCreateResponse {
  run_id: string
  turn_id?: string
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

export interface AgentTurnResponse {
  turn_id: string
  run_id: string
  status: string
  sandbox_pending: boolean
  active_child: boolean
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
  type: string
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
      turn_id?: string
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

export interface AgentRunMessagesItemResponse {
  request_id?: string | null
  response?: string | null
  thread_id?: string | null
  status?: "loading" | null
  stream_event: unknown[]
  metadata?: Record<string, unknown> | null
}

export interface AgentRunMessagesEvent extends AgentRunStreamEvent {
  type: "messages"
  items: AgentRunMessagesItemResponse[]
}

export interface AgentRunEndEvent extends AgentRunStreamEvent {
  type: "end"
  status: "completed" | "failed" | "cancelled" | "interrupted"
  error?: string
}

/**
 * 提交普通对话输入，将附件 ID 放在 request_metadata（type 为 chat），并在顶层附带可选 model_spec。
 */
export const createAgentRun = (
  query: string,
  agentId: string,
  threadId: string,
  attachmentFileIds: string[],
  modelSpec?: string,
  dispatchPolicy: DispatchPolicy = "enqueue",
) =>
  apiClient.apiPost<
    AgentRunCreateResponse | QueuedAgentRunResponse | RejectedAgentRunResponse,
    AgentRunCreateRequest
  >(
    "/api/agent/runs",
    {
      query,
      dispatch_policy: dispatchPolicy,
      agent_id: agentId,
      thread_id: threadId,
      ...(modelSpec ? { model_spec: modelSpec } : {}),
      request_metadata: {
        type: "chat",
        attachment_file_ids: attachmentFileIds,
      },
    },
    { requiresAuth: true }
  )

/**
 * 根据会话详情中的 Run ID 和会话 ID，重建已有 Run 的 SSE 订阅地址。
 */
export const buildAgentRunStreamUrl = (runId: string, threadId: string) =>
  `/api/agent/runs/${encodeURIComponent(runId)}/events?thread_id=${encodeURIComponent(threadId)}`

/**
 * 构造等待区请求的 SSE 订阅地址。
 */
export const buildAgentRunRequestStreamUrl = (requestId: string) =>
  `/api/agent/runs/requests/${encodeURIComponent(requestId)}/events`

/**
 * 提交 Agent 提问的回答，创建新的 Resume Run 继续父 Run 的 checkpoint。
 */
export const resumeAgentRun = (
  createdByRunId: string,
  request: AgentRunCreateRequest
) =>
  apiClient.apiPost<AgentRunResumeResponse, AgentRunCreateRequest>(
    `/api/agent/runs/${encodeURIComponent(createdByRunId)}/resume`,
    request,
    { requiresAuth: true }
  )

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
    typeof (event as { type?: unknown }).type !== "string"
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
  onEvent?: (event: AgentRunStreamEvent) => void | Promise<void>
): Promise<AgentRunEndEvent> => {
  const response = await apiClient.apiFetch(streamUrl, {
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
        if (event?.type === "end") return event as AgentRunEndEvent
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
  requestId: string,
  signal: AbortSignal,
  onEvent?: (event: AgentRunRequestStreamEvent) => void | Promise<void>
): Promise<AgentRunRequestStreamEvent | null> => {
  const response = await apiClient.apiFetch(
    buildAgentRunRequestStreamUrl(requestId),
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

/** 对整个 Turn 的当前主 Run、子任务和沙箱发起取消。 */
export const cancelAgentTurn = (turnId: string) =>
  apiClient.apiPost<AgentTurnResponse>(
    `/api/agent/turns/${encodeURIComponent(turnId)}/cancel`,
    undefined,
    { requiresAuth: true }
  )

/** Run 流结束后，独立确认 Turn 的子任务及沙箱已清理。 */
export const getAgentTurn = (turnId: string, signal: AbortSignal) =>
  apiClient.apiGet<AgentTurnResponse>(
    `/api/agent/turns/${encodeURIComponent(turnId)}`,
    { requiresAuth: true, cache: "no-store", signal }
  )

/**
 * 请求取消指定 Run，返回后端当前状态；cancel_requested 仍需等待最终取消结果。
 */
export const cancelAgentRun = (runId: string) =>
  apiClient.apiPost<AgentRunCancelResponse>(
    `/api/agent/runs/${encodeURIComponent(runId)}/cancel`,
    undefined,
    { requiresAuth: true }
  )

/**
 * 读取会话当前等待区请求列表与派生队列状态快照。
 */
export const getThreadQueueSnapshot = (threadId: string) =>
  apiClient.apiGet<ThreadQueueSnapshotResponse>(
    `/api/agent/threads/${encodeURIComponent(threadId)}/requests`,
    { requiresAuth: true }
  )

/**
 * 在 paused 状态下按队头顺序恢复派发并投入 ARQ。
 */
export const continueThreadQueue = (threadId: string) =>
  apiClient.apiPost<AgentRunCreateResponse>(
    `/api/agent/threads/${encodeURIComponent(threadId)}/requests/continue`,
    undefined,
    { requiresAuth: true }
  )

/**
 * 按 request_id 查询单条请求视图，可随所属监听流程一并取消。
 */
export const getAgentRunRequest = (requestId: string, signal?: AbortSignal) =>
  apiClient.apiGet<AgentRunRequestViewResponse>(
    `/api/agent/runs/requests/${encodeURIComponent(requestId)}`,
    { requiresAuth: true, ...(signal ? { signal } : {}) }
  )

/**
 * 逻辑软取消等待区中尚未晋升为 Run 的排队请求。
 */
export const cancelQueuedAgentRunRequest = (requestId: string) =>
  apiClient.apiDelete<CancelledAgentRunRequestResponse>(
    `/api/agent/runs/requests/${encodeURIComponent(requestId)}`,
    { requiresAuth: true }
  )

/**
 * 将等待区请求原地升级为 steer（仅允许存在运行中的 chat Run，返回 202）。
 */
export const steerQueuedAgentRunRequest = (requestId: string) =>
  apiClient.apiPost<QueuedAgentRunResponse>(
    `/api/agent/runs/requests/${encodeURIComponent(requestId)}/steer`,
    undefined,
    { requiresAuth: true }
  )
