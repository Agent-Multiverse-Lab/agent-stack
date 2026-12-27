import type { TFunction } from "i18next"
import { fields, parseJson, text } from "./tool-output"

function position(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0
}

export function renderKnowledgeDocumentResult(name: string, value: unknown, t: TFunction) {
  const data = fields(parseJson(value))
  if (text(data.error)) return <p role="alert" className="text-destructive">{text(data.error)}</p>
  if (data.error || data.status === "error") return null

  if (name === "list_kbs" || name === "search_file") {
    const bases = name === "list_kbs"
    const rows = bases ? data.knowledge_bases : data.files
    if (!Array.isArray(rows) || rows.length > 20) return null
    if (!rows.length) return <p>{t(bases ? "No selected knowledge bases available" : "No matching files")}</p>
    const items = rows.map((row) => {
      const entry = fields(row)
      const id = text(bases ? entry.kb_id : entry.file_id)
      const label = text(bases ? entry.name : entry.file_name)
      if (!id || !label) return null
      return (
        <li key={id} className="flex flex-wrap items-baseline justify-between gap-x-2 py-1">
          <span className="font-medium">{label}</span>
          <code className="text-muted-foreground">{id}</code>
        </li>
      )
    })
    if (items.includes(null)) return null
    return <>
      <ul className="divide-y divide-border/60">{items}</ul>
      {data.has_more === true && <p className="text-muted-foreground">{t("More results available")}</p>}
    </>
  }

  const title = text(data.file_name)
  const lines = data.lines
  if (!title || !Array.isArray(lines) || lines.length > 80) return null
  const items = lines.map((row) => {
    const { line, column, text: content, truncated } = fields(row)
    if (!position(line) || !position(column) || typeof content !== "string") return null
    return (
      <li key={line} className="grid grid-cols-[auto_1fr] items-start gap-2">
        <span className="font-mono tabular-nums text-muted-foreground">L{line}{column > 1 && `:${column}`}</span>
        <span className="min-w-0 whitespace-pre-wrap">{column > 1 && "…"}{content}{truncated === true && "…"}</span>
      </li>
    )
  })
  if (items.includes(null)) return null
  const more = data.has_more === true
  if (more && (!position(data.next_line) || !position(data.next_column))) return null
  return <>
    <div className="mb-1 flex flex-wrap items-baseline gap-x-2">
      <span className="font-medium">{title}</span>
      <code className="text-muted-foreground">{text(data.kb_id)} · {text(data.file_id)}</code>
    </div>
    {!items.length ? <p>{t("No matching lines")}</p> : <ol className="space-y-0.5">{items}</ol>}
    {more && <p className="mt-1 text-muted-foreground">
      {t("Resume at line {{line}}, column {{column}}", { line: data.next_line, column: data.next_column })}
    </p>}
  </>
}
