import { apiClient } from "@/api/client"

export const sessionPath = (id: string) => `/api/v1/agents/sessions/${encodeURIComponent(id)}`

// 仅重试一次传输错误。保持请求体和幂等键不变，HTTP 错误交给调用方处理。
export async function postSessionCommand<T, Body>(path: string, body: Body, key: string = crypto.randomUUID()) {
  const options = { requiresAuth: true, headers: { "Idempotency-Key": key } }
  const submit = () => apiClient.apiPost<T, Body>(path, body, options)
  try {
    return await submit()
  } catch (error) {
    if (!(error instanceof TypeError)) throw error
    return submit()
  }
}

export enum AgentSessionCommandType {
  MESSAGE = "agent.session.input.message",
  RESUME = "agent.session.input.resume",
  CANCEL = "agent.session.input.cancel",
  CONTINUE = "agent.session.input.continue",
  PROMOTE = "agent.session.input.promote",
  CANCEL_INPUT = "agent.session.input.cancel_input",
  TREE_STOP = "agent.session.tree.stop",
  TREE_CONTINUE = "agent.session.tree.continue",
}

type InputEvent =
  | { type: AgentSessionCommandType.MESSAGE; input: { role: "user"; content: { type: "input_text"; text: string }[] }[]
      options: { mode: "follow_up" | "steer" | "reject"; attachment_file_ids: string[]; model?: string } }
  | { type: AgentSessionCommandType.RESUME; turn_id?: string; expected_run_id: string; waitpoint_id?: string
      root_thread_id?: string; response: { type: "answer"; answers: Record<string, string> } }
  | { type: AgentSessionCommandType.CANCEL; turn_id?: string; expected_run_id: string; root_thread_id?: string }
  | { type: AgentSessionCommandType.CONTINUE }
  | { type: AgentSessionCommandType.TREE_STOP | AgentSessionCommandType.TREE_CONTINUE }
  | { type: AgentSessionCommandType.PROMOTE | AgentSessionCommandType.CANCEL_INPUT; input_id: string }

export function sendSessionEvent<T>(sessionId: string, event: InputEvent, key?: string) {
  return postSessionCommand<T, { events: InputEvent[] }>(
    `${sessionPath(sessionId)}/events`, { events: [event] }, key,
  )
}

export interface InputReceipt {
  event_id: string
  event_type: string
  session_id: string
  input_id: string | null
  run_id: string | null
  turn_id: string | null
}

export const getInputReceipt = (threadId: string, key: string) =>
  apiClient.apiGet<InputReceipt>(
    `${sessionPath(threadId)}/receipt?idempotency_key=${encodeURIComponent(key)}`,
    { requiresAuth: true },
  )
