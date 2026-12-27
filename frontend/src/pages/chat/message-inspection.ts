import type { ModelUsage } from "@/api/thread"
import type { ChatMessage } from "./types"
import { toolLabels } from "./tool-labels"

const record = (value: unknown): value is Record<string, unknown> =>
  Boolean(value) && typeof value === "object" && !Array.isArray(value)
const count = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) >= 0
export function parseMessageTime(value: unknown) {
  if (typeof value !== "string") return null
  // 旧版历史记录中的无时区时间是 UTC。
  const iso = /^\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?$/.test(value) ? value + "Z" : value
  const parsed = Date.parse(iso)
  return Number.isFinite(parsed) ? parsed : null
}

function usage(value: unknown): ModelUsage | null {
  if (!record(value)) return null
  const { input_tokens, output_tokens, total_tokens, cache_read_tokens, reasoning_tokens } = value
  if (!count(input_tokens) || !count(output_tokens) || !count(total_tokens)) return null
  return {
    input_tokens, output_tokens, total_tokens,
    cache_read_tokens: count(cache_read_tokens) && cache_read_tokens <= input_tokens ? cache_read_tokens : null,
    reasoning_tokens: count(reasoning_tokens) && reasoning_tokens <= output_tokens ? reasoning_tokens : null,
  }
}

const statuses = new Map([
  ["completed", "Completed"], ["failed", "Failed"], ["error", "Failed"],
  ["cancelled", "Cancelled"], ["interrupted", "Interrupted"], ["abandoned", "Stopped"],
  ["running", "Running"], ["pending", "Pending"],
])

export interface TimingRecord {
  id: number
  sequence: number | null
  kind: "Model" | "Tool" | "Message" | "User input"
  tool?: string
  status?: string
  startedAt: number | null
  finishedAt: number | null
  durationMs: number | null
  usage: ModelUsage | null
}

function emptySummary() {
  return { calls: 0, missing: 0, input: 0, output: 0, total: 0, cache: 0, observedInput: 0, reasoning: null as number | null }
}

export type UsageSummary = ReturnType<typeof emptySummary>
export interface RunInspection {
  model: string | null
  failureKind: string
  start: number | null
  end: number | null
  rows: TimingRecord[]
  summary: UsageSummary
  loaded: Map<string | null, UsageSummary>
}

function accumulate(summary: UsageSummary, metrics: ModelUsage | null) {
  if (!metrics) {
    summary.missing++
    return
  }
  summary.calls++
  summary.input += metrics.input_tokens
  summary.output += metrics.output_tokens
  summary.total += metrics.total_tokens
  if (metrics.cache_read_tokens != null) {
    summary.observedInput += metrics.input_tokens
    summary.cache += metrics.cache_read_tokens
  }
  if (metrics.reasoning_tokens != null) summary.reasoning = (summary.reasoning ?? 0) + metrics.reasoning_tokens
}

// 同一持久消息可能拆成推理、正文和多个工具块。只按历史消息 ID 观察一次。
export function inspectMessages(messages: ChatMessage[], threadId?: string) {
  const runs = new Map<string, RunInspection>()
  const loaded: RunInspection["loaded"] = new Map()
  const summary = emptySummary()
  let latest: ModelUsage | null = null
  const seen = new Set<number>()
  for (const { payload: { event } } of messages) {
    if (!record(event) || !record(event.run) || typeof event.run.run_id !== "string" ||
        !count(event.message_id) || seen.has(event.message_id) ||
        (event.thread_id && event.thread_id !== threadId)) continue
    seen.add(event.message_id)
    const run = event.run
    const id = event.run.run_id
    let details = runs.get(id)
    if (!details) {
      const model = typeof run.model_spec === "string" ? run.model_spec.trim() || null : null
      details = {
        model, failureKind: record(run.metadata) ? String(run.metadata.failure_kind ?? "") : "",
        start: parseMessageTime(run.started_at), end: parseMessageTime(run.finished_at), rows: [], summary: emptySummary(), loaded,
      }
      runs.set(id, details)
    }
    const kind = event.role === "user" ? "User input"
      : event.message_type === "tool_audit" || event.role === "tool" ? "Tool"
      : event.is_model_operation === true ? "Model" : "Message"
    const metrics = kind === "Model" ? usage(event.usage) : null
    details.rows.push({
      id: event.message_id, sequence: count(event.sequence) ? event.sequence : null, kind,
      tool: kind === "Tool" ? toolLabels.get(String(event.name)) : undefined,
      status: statuses.get(String(event.execution_status ?? event.status)),
      startedAt: parseMessageTime(event.started_at) ?? (kind === "User input" ? parseMessageTime(event.created_at) : null),
      finishedAt: parseMessageTime(event.finished_at),
      durationMs: count(event.duration_ms) ? event.duration_ms : null,
      usage: metrics,
    })
    if (kind === "Model") {
      // 历史按显示顺序返回。最近一次未上报时不能沿用上一轮的输入量。
      latest = metrics
      accumulate(summary, metrics)
      const bucket = loaded.get(details.model) ?? emptySummary()
      accumulate(bucket, metrics)
      loaded.set(details.model, bucket)
      accumulate(details.summary, metrics)
    }
  }
  return { runs, loaded, summary, latest }
}

export type HistoryInspection = ReturnType<typeof inspectMessages>
