import type { KnowledgeSource } from "@/api/knowledge"
import type { ChatMessage } from "./types"

export type AnswerSource = { title: string; excerpt: string } & (
  | { kind: "web"; url: string; relevance?: string }
  | { kind: "knowledge"; kbId: string; fileId: string; chunkId: string; source?: KnowledgeSource }
)

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? value as Record<string, unknown> : {}
const text = (value: unknown) => typeof value === "string" ? value.trim() : ""

// Keep result cards and answer references consistent across search providers.
export function webEvidence(row: Record<string, unknown>) {
  const excerpt = text(row.snippet) || text(row.relevant_content) || text(row.content) ||
    text(row.raw_content) || text(row.content_preview)
  const { score, score_max: max } = row
  if (typeof score !== "number" || !Number.isFinite(score)) return { excerpt }
  const scale = typeof max === "number" && Number.isFinite(max) && max > 0 ? ` / ${max}` : ""
  return { excerpt, relevance: score.toFixed(2) + scale }
}

export function webUrl(value: unknown) {
  try {
    const url = new URL(text(value))
    if (url.username || url.password || !["http:", "https:"].includes(url.protocol)) return
    return url.href
  } catch {
    return
  }
}

// ToolMessage.content can be a JSON string, structured data, or a text block.
function toolPayload(output: unknown) {
  const wrapper = record(output)
  if (wrapper.error || wrapper.status === "error") return {}
  let value = record(wrapper.artifact).structured_content ??
    (wrapper.url ? wrapper : wrapper.content ?? output)
  if (Array.isArray(value) && value.length === 1 && record(value[0]).type === "text") {
    value = record(value[0]).text
  }
  if (typeof value === "string") {
    try {
      value = JSON.parse(value)
    } catch {
      return {}
    }
  }
  return Array.isArray(value) ? { results: value } : record(value)
}

function location(value: unknown): KnowledgeSource | undefined {
  const { revision, generation, start_line, end_line } = record(value)
  if (typeof revision !== "number" || typeof generation !== "string") return
  return {
    revision, generation,
    start_line: typeof start_line === "number" ? start_line : null,
    end_line: typeof end_line === "number" ? end_line : null,
  }
}

function extractResults(name: string, output: unknown): AnswerSource[] {
  const payload = toolPayload(output)
  if (payload.error || payload.status === "error") return []
  if (name === "knowledge_search") {
    const kbId = text(payload.kb_id)
    const hits = payload.hits ?? payload.citations
    if (!kbId || !Array.isArray(hits)) return []
    return hits.flatMap((hit) => {
      const row = record(hit)
      const fileId = text(row.file_id)
      const chunkId = text(row.chunk_id)
      const excerpt = text(row.content) || text(row.excerpt)
      if (!fileId || !chunkId || !excerpt) return []
      return [{
        kind: "knowledge" as const, title: text(row.file_name) || fileId, excerpt,
        kbId, fileId, chunkId, source: location(row.source),
      }]
    })
  }
  const results = name === "web_fetch" ? [payload] : payload.results
  if (!Array.isArray(results)) return []
  return results.flatMap((result) => {
    const row = record(result)
    const url = webUrl(row.url)
    const evidence = webEvidence(row)
    if (!url || !evidence.excerpt) return []
    return [{ kind: "web" as const, url, title: text(row.title) || new URL(url).hostname, ...evidence }]
  })
}

// useThread replaces changed messages. Reuse immutable search results while new
// stream chunks arrive, releasing them when the message leaves the session.
const resultsByMessage = new WeakMap<ChatMessage, AnswerSource[]>()

export function collectAnswerSources(
  messages: ChatMessage[],
  threadId: string | undefined,
  previous: AnswerSource[] = [],
): AnswerSource[] {
  const sources = [...previous]
  for (const message of messages) {
    if (message.type !== "ai" || message.payload.type !== "tool") continue
    const event = record(message.payload.event)
    if (event.type !== "tool_call" || event.status !== "completed" || event.error) continue
    if (event.thread_id && event.thread_id !== threadId) continue
    if (!text(event.run_id ?? record(event.run).run_id)) continue
    const name = text(event.name)
    if (!["knowledge_search", "web_search", "web_fetch"].includes(name)) continue
    let results = resultsByMessage.get(message)
    if (!results) {
      results = extractResults(name, event.output)
      resultsByMessage.set(message, results)
    }
    for (const source of results) {
      const duplicate = sources.some((existing) => existing.excerpt === source.excerpt && (
        source.kind === "web"
          ? existing.kind === "web" && source.url === existing.url
          : existing.kind === "knowledge" && source.kbId === existing.kbId &&
            source.fileId === existing.fileId && source.chunkId === existing.chunkId &&
            source.source?.revision === existing.source?.revision &&
            source.source?.generation === existing.source?.generation
      ))
      if (!duplicate) sources.push(source)
    }
  }
  return sources
}
