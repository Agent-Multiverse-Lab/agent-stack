import type { TFunction } from "i18next"
import { webEvidence, webUrl } from "@/pages/chat/answer-sources"
import { fields, parseJson, text } from "./tool-output"

function knowledgeHit(row: Record<string, unknown>, t: TFunction) {
  const title = text(row.file_name) || text(row.file_id)
  const excerpt = text(row.content) || text(row.excerpt)
  if (!title || !excerpt) return null
  const source = fields(row.source)
  return <>
    <div className="flex flex-wrap items-baseline gap-x-2 text-muted-foreground">
      <span className="font-medium text-foreground">{title}</span>
      {typeof row.chunk_index === "number" && <span>{t("Chunk")} {row.chunk_index + 1}</span>}
      {typeof source.start_line === "number" && <span>L{source.start_line}
        {typeof source.end_line === "number" && source.end_line !== source.start_line && `–${source.end_line}`}
      </span>}
      {typeof row.score === "number" && <span>{text(row.score_type) || t("Similarity")} {row.score.toFixed(3)}</span>}
      {typeof row.rerank_score === "number" && <span>{t("Rerank score")} {row.rerank_score.toFixed(3)}</span>}
    </div>
    <p className="whitespace-pre-wrap">{excerpt}</p>
  </>
}

function webHit(row: Record<string, unknown>, t: TFunction) {
  const url = webUrl(row.url)
  const title = text(row.title) || text(row.url)
  const { excerpt, relevance } = webEvidence(row)
  if (!title || (!url && !excerpt)) return null
  return <>
    {url ? (
      <a href={url} target="_blank" rel="noopener noreferrer" className="font-medium text-primary hover:underline">
        {title} <span className="font-normal text-muted-foreground">· {new URL(url).hostname}</span>
      </a>
    ) : <span className="font-medium">{title}</span>}
    {relevance && <span className="ml-2 text-muted-foreground">{t("Relevance {{value}}", { value: relevance })}</span>}
    {excerpt && <p className="whitespace-pre-wrap">{excerpt}</p>}
  </>
}

export function renderSearchResult(name: string, value: unknown, t: TFunction) {
  const parsed = parseJson(value)
  const data = fields(parsed)
  if (text(data.error)) return <p role="alert" className="text-destructive">{text(data.error)}</p>
  if (data.error || data.status === "error") return null
  const knowledge = name === "knowledge_search"
  if (knowledge && data.available_bases) {
    const choices = Object.entries(fields(data.available_bases))
    if (!choices.length || choices.length > 100 || choices.some(([, label]) => !text(label))) return null
    return <>
      <p className="mb-1 text-muted-foreground">{text(data.message) || t("Knowledge Bases")}</p>
      <ul>{choices.map(([id, label]) => <li key={id}>{text(label)} · <code>{id}</code></li>)}</ul>
    </>
  }
  const rows = knowledge ? data.hits ?? data.citations
    : name === "web_fetch" ? [data] : Array.isArray(parsed) ? parsed : data.results
  if (!Array.isArray(rows) || rows.length > 100) return null
  const items = rows.map((row) => knowledge ? knowledgeHit(fields(row), t) : webHit(fields(row), t))
  if (items.some((item) => !item)) return null
  return <>
    <p className="text-muted-foreground">
      {text(data.kb_id) || text(data.query) || t("Search results")} · {items.length}
    </p>
    {text(data.answer) && <p className="whitespace-pre-wrap">{text(data.answer)}</p>}
    {items.length === 0 ? <p>{t(knowledge ? "No matching chunks" : "No items found")}</p> : (
      <ol className="divide-y divide-border/60">
        {items.map((item, index) => <li key={index} className="space-y-1 py-2 last:pb-0">{item}</li>)}
      </ol>
    )}
  </>
}
