import type { CooperationSession } from "@/api/cooperation"
import type { ChatRenderItem, ToolExecutionStatus } from "./types"

type Action = "create" | "submit" | "message" | "list" | "agents" | "wait" | "result" | "cancel"
const actions = new Map<string, Action>([
  ["create_session", "create"], ["spawn_agent", "create"],
  ["submit_input", "submit"], ["send_task", "submit"], ["send_message", "message"],
  ["list_sessions", "list"], ["list_agents", "agents"],
  ["wait_inputs", "wait"], ["wait_sessions", "wait"], ["wait_for_turns", "wait"],
  ["get_result", "result"], ["get_turn", "result"], ["cancel_turn", "cancel"],
])

export function cooperationAction(name: string) {
  return actions.get(name)
}

type Row = Record<string, unknown>
const record = (value: unknown): Row =>
  value && typeof value === "object" && !Array.isArray(value) ? value as Row : {}
const list = (value: unknown): unknown[] => Array.isArray(value) ? value : []
const text = (value: unknown) => typeof value === "string" ? value.trim() : ""

// 历史记录可能是序列化字符串，流式 ToolMessage 还可能携带单个文本块。
function parse(value: unknown): unknown {
  if (Array.isArray(value) && value.length === 1 && record(value[0]).type === "text") {
    value = record(value[0]).text
  }
  if (typeof value !== "string") return value
  try {
    return JSON.parse(value)
  } catch {
    return undefined
  }
}

interface Call {
  name: string
  status: ToolExecutionStatus
  args?: unknown
  output?: unknown
}

function resultOf(call: Call) {
  // 只从完成的工具回执定位会话，不读取模型正文、工具参数碎片或出错文本中的 ID。
  const raw = call.status === "completed" ? parse(call.output) : undefined
  const result = record(raw)
  const rows = Array.isArray(raw) ? raw : call.name === "wait_inputs" ? list(result.results)
    : call.name === "wait_sessions" ? list(result.updates) : [result]
  return { rows: rows.map(record), timedOut: result.wait_timed_out === true, count: Array.isArray(raw) ? raw.length : null }
}

export function threadId(row: Row) {
  const id = text(row.thread_id ?? row.sender_thread_id)
  return id.length <= 128 && /^[\w:-][\w.:-]*$/.test(id) ? id : ""
}

// 每个聊天窗口独立索引，等待工具可以从同一会话之前的执行段找回任务归属。
export function cooperationReceipts(items: ChatRenderItem[]) {
  const inputs = new Map<string, string>()
  const turns = new Map<string, string>()
  const names = new Map<string, string>()
  for (const item of items) {
    if (item.kind !== "agent_run") continue
    for (const block of item.processBlocks) {
      if (block.kind !== "tool_call" || block.status !== "completed" || !cooperationAction(block.name)) continue
      for (const row of resultOf(block).rows) {
        const id = threadId(row)
        if (!id) continue
        if (text(row.input_id)) inputs.set(text(row.input_id), id)
        if (text(row.turn_id)) turns.set(text(row.turn_id), id)
        const name = text(row.title) || text(row.name)
        if (name) names.set(id, name)
      }
    }
  }
  return { inputs, turns, names }
}

export interface SessionTarget {
  id: string
  name: string
  path: string
  status: string
}

export function cooperationSummary(
  call: Call, sessions: CooperationSession[], receipts: ReturnType<typeof cooperationReceipts>,
) {
  const args = record(parse(call.args))
  const { rows, timedOut, count } = resultOf(call)
  const targets = new Map<string, SessionTarget>()
  function add(id: string | undefined, row: Row = {}, status = "") {
    if (!id) return
    const previous = targets.get(id)
    if (previous) {
      // 同一会话可能接收多个输入。合并入口时保留其中的失败提示。
      if (status === "failed" || status === "rejected") previous.status = status
      return
    }
    const session = sessions.find((item) => item.thread_id === id)
    const path = session?.path || text(row.path)
    const name = session?.title || text(row.title) || session?.name || text(row.name) || receipts.names.get(id) || path.split("/").pop() || id
    targets.set(id, { id, name, path, status })
  }
  for (const row of rows) {
    if (call.name !== "list_agents") add(threadId(row), row, text(row.status))
  }

  // 针对尚未返回的调用，只有精确的 ID、同树完整路径或任务回执才可跳转。
  if (call.name === "wait_sessions" || (!targets.size && ["submit_input", "send_message", "send_task"].includes(call.name))) {
    const refs = call.name === "wait_sessions" ? list(args.targets) : [args.target ?? args.thread_id]
    for (const ref of refs) {
      const value = text(ref)
      if (!value) continue
      const match = sessions.find((item) => item.thread_id === value ||
        (value.startsWith("/") && item.path === value))
      add(match?.thread_id)
    }
  }
  if (!targets.size && ["wait_inputs", "wait_for_turns", "get_result", "get_turn", "cancel_turn"].includes(call.name)) {
    for (const ref of [args.input_id, ...list(args.input_ids)]) add(receipts.inputs.get(text(ref)))
    for (const ref of [args.turn_id, ...list(args.turn_ids)]) {
      const id = text(ref)
      if (id) add(receipts.turns.get(id) ?? sessions.find((item) => item.turn_id === id)?.thread_id)
    }
  }

  return {
    targets: Array.from(targets.values()),
    timedOut,
    pendingName: !targets.size && call.name === "create_session" ? text(args.name) : "",
    count,
  }
}
