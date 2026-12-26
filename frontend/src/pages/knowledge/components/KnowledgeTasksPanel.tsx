import { useEffect, useRef, useState } from "react"
import { Download, RefreshCw, X } from "lucide-react"
import { retryKnowledgeParse, cancelKnowledgeTask, listKnowledgeTasks, saveKnowledgeDownload } from "@/api/knowledge"
import type { KnowledgeTask, RetrievalReport } from "@/api/knowledge"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { useTranslation } from "@/i18n"
import { formatDateTime } from "@/pages/knowledge/lib/format"

const MAX_POLL_RETRIES = 3

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

function isRetrievalReport(report: unknown): report is RetrievalReport {
  if (!isRecord(report)) return false
  if (!isRecord(report.selection) || typeof report.selection.recommended_top_k !== "number") return false
  if (!Array.isArray(report.summary_by_k) || !Array.isArray(report.queries)) return false
  const validSummary = report.summary_by_k.every((row) =>
    isRecord(row) &&
    typeof row.split === "string" &&
    typeof row.k === "number" &&
    typeof row.query_count === "number" &&
    typeof row.hit_rate === "number" &&
    typeof row.precision === "number" &&
    typeof row.recall === "number" &&
    typeof row.f1 === "number"
  )
  if (!validSummary) return false
  return report.queries.every((query) =>
    isRecord(query) &&
    typeof query.query_id === "string" &&
    typeof query.query === "string" &&
    Array.isArray(query.relevant_chunk_ids) &&
    Array.isArray(query.retrieved_chunk_ids) &&
    Array.isArray(query.matched_chunk_ids)
  )
}

export function KnowledgeTasksPanel({
  kbId,
  evaluationsOnly = false,
  version = 0,
  embedded = false
}: {
  kbId: string
  evaluationsOnly?: boolean
  version?: number
  embedded?: boolean
}) {
  const { t } = useTranslation()
  const [tasks, setTasks] = useState<KnowledgeTask[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [error, setError] = useState("")
  const [pollingPaused, setPollingPaused] = useState(false)
  const [loading, setLoading] = useState(true)
  const [reload, setReload] = useState(0)
  const [busy, setBusy] = useState(false)
  const reportRef = useRef<HTMLElement>(null)

  function operationLabel(operation: string) {
    switch (operation) {
      case "parse": return t("Parse")
      case "index": return t("Index")
      case "extract": return t("Graph extraction")
      case "delete": return t("Delete file")
      case "evaluate": return t("Retrieval evaluation")
      case "benchmark": return t("Generate dataset")
      case "evaluation_run": return t("Run evaluation")
      default: return operation
    }
  }

  function statusLabel(status: string) {
    switch (status) {
      case "pending": return t("Pending")
      case "running": return t("Running")
      case "completed": return t("Completed")
      case "failed": return t("Failed")
      case "cancelled": return t("Cancelled")
      default: return status
    }
  }

  useEffect(() => {
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    let hadActiveTasks = false
    let consecutiveFailures = 0
    setPollingPaused(false)
    async function load() {
      try {
        const items = await listKnowledgeTasks(kbId)
        if (!active) return
        consecutiveFailures = 0
        setTasks(items)
        setError("")
        setPollingPaused(false)
        const hasActive = items.some(item => ["pending", "running"].includes(item.status))
        hadActiveTasks = hasActive
        if (hasActive) timer = setTimeout(load, 2000)
      } catch (e) {
        if (!active) return
        setError(e instanceof Error ? e.message : t("Failed to load tasks"))
        if (hadActiveTasks) {
          consecutiveFailures += 1
          if (consecutiveFailures <= MAX_POLL_RETRIES) {
            timer = setTimeout(load, 2000 * 2 ** consecutiveFailures)
          } else {
            setPollingPaused(true)
          }
        }
      } finally {
        if (active) setLoading(false)
      }
    }
    void load()
    return () => { active = false; clearTimeout(timer) }
  }, [kbId, reload, version, t])

  useEffect(() => {
    if (selected) reportRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" })
  }, [selected])

  async function updateTask(task: KnowledgeTask, retry = false) {
    if (busy) return
    setBusy(true)
    try {
      if (retry) setSelected((await retryKnowledgeParse(task.task_id)).task_id)
      else await cancelKnowledgeTask(kbId, task.task_id)
      setReload(v => v + 1)
    } catch (e) { setError(e instanceof Error ? e.message : t("Task action failed")) }
    finally { setBusy(false) }
  }
  const visible = tasks.filter(task => !evaluationsOnly || task.operation === "evaluate")
  const task = tasks.find(item => item.task_id === selected)
  const taskReport: unknown = task?.report ?? null
  const hasReport = taskReport !== null && taskReport !== undefined
  const retrievalReport = isRetrievalReport(taskReport) ? taskReport : null
  const containerClassName = embedded
    ? "flex flex-col p-(--page-padding)"
    : "flex h-full min-h-0 flex-1 flex-col overflow-auto p-(--page-padding)"
  return <div className={containerClassName}>
    <div className="mb-4 flex items-center justify-between"><h2 className="text-sm font-semibold">{evaluationsOnly ? t("Evaluation history") : t("Processing tasks")}</h2><Button size="sm" variant="ghost" onClick={() => setReload(v => v + 1)}><RefreshCw />{t("Refresh")}</Button></div>
    {error && (
      <div role="alert" className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-md border border-destructive-border bg-destructive-muted px-3 py-2 text-sm text-destructive">
        <span>{pollingPaused ? t("Polling paused ({{error}}). Click to retry.", { error }) : error}</span>
        <Button size="sm" variant="outline" onClick={() => setReload(v => v + 1)}>
          {t("Retry")}
        </Button>
      </div>
    )}
    <Table><TableHeader><TableRow><TableHead>{t("Task")}</TableHead><TableHead>{t("Status")}</TableHead><TableHead>{t("Progress")}</TableHead><TableHead>{t("Submitted")}</TableHead><TableHead>{t("Actions")}</TableHead></TableRow></TableHeader><TableBody>
      {visible.map(item => {
        const isActive = ["pending", "running"].includes(item.status)
        const badgeVariant = item.status === "failed"
          ? "destructive"
          : item.status === "completed"
            ? "success"
            : item.status === "cancelled"
              ? "outline"
              : "secondary"
        return <TableRow key={item.task_id} className={selected === item.task_id ? "bg-selection/60 hover:bg-selection" : undefined}><TableCell><Button variant="ghost" size="sm" onClick={() => setSelected(item.task_id)}>{operationLabel(item.operation)}</Button></TableCell><TableCell><Badge variant={badgeVariant}>{isActive && <Spinner className="size-3" />}{statusLabel(item.status)}</Badge></TableCell><TableCell className="tabular-nums">
        <div>{item.completed} / {item.total}</div>
        <span className="text-xs text-muted-foreground">
          {t("{{succeeded}} succeeded · {{failed}} failed", { succeeded: item.completed - (item.failed ?? 0), failed: item.failed ?? 0 })}
          {["cancelled", "failed"].includes(item.status) && ` · ${t("{{count}} unprocessed", { count: item.total - item.completed })}`}
        </span>
      </TableCell><TableCell>{formatDateTime(item.created_at)}</TableCell><TableCell>{isActive ? <Button variant="ghost" size="sm" disabled={busy || item.cancel_requested} onClick={() => updateTask(item)}>{item.cancel_requested ? t("Cancelling") : t("Cancel remaining")}</Button> : <Button variant="ghost" size="sm" onClick={() => setSelected(item.task_id)}>{t("View results")}</Button>}</TableCell></TableRow>
      })}
      {!visible.length && <TableRow><TableCell colSpan={5} className="h-32 text-center text-muted-foreground">{loading ? t("Loading tasks…") : t("No tasks yet")}</TableCell></TableRow>}
    </TableBody></Table>
    {task && <section ref={reportRef} className="mt-6 grid gap-3"><div className="flex items-center justify-between gap-2"><h3 className="text-sm font-semibold">{t("{{operation}} results", { operation: operationLabel(task.operation) })}</h3><div className="flex items-center gap-2"><Button variant="outline" size="sm" onClick={() => saveKnowledgeDownload(new Blob([JSON.stringify(task.report ?? task, null, 2)], { type: "application/json" }), `knowledge-${task.task_id}.json`)}><Download />{t("Download report")}</Button><Button variant="ghost" size="icon-sm" aria-label={t("Close")} onClick={() => setSelected(null)}><X /></Button></div></div>
      {task.operation === "parse" && ["failed", "cancelled"].includes(task.status) && task.completed - (task.failed ?? 0) < task.total &&
        <Button variant="outline" size="sm" className="justify-self-start" disabled={busy} onClick={() => updateTask(task, true)}>{t("Retry failed parses")}</Button>}
      {task.error && <p role="alert" className="text-sm text-destructive">{task.error}</p>}
      {retrievalReport && <><p className="text-sm">{t("Recommended Top K: {{k}}", { k: retrievalReport.selection.recommended_top_k })}</p><Table><TableHeader><TableRow>{[t("Split"), "K", t("Queries"), t("Hit rate"), t("Precision"), t("Recall"), "F1"].map(label => <TableHead key={label}>{label}</TableHead>)}</TableRow></TableHeader><TableBody>{retrievalReport.summary_by_k.map(row => <TableRow key={`${row.split}-${row.k}`}><TableCell>{row.split}</TableCell><TableCell>{row.k}</TableCell><TableCell>{row.query_count}</TableCell>{[row.hit_rate, row.precision, row.recall, row.f1].map((value, index) => <TableCell key={index} className="tabular-nums">{(value * 100).toFixed(1)}%</TableCell>)}</TableRow>)}</TableBody></Table><Table><TableHeader><TableRow><TableHead>{t("Query")}</TableHead><TableHead>{t("Matched labels")}</TableHead><TableHead>{t("Retrieved chunks")}</TableHead></TableRow></TableHeader><TableBody>{retrievalReport.queries.map(query => <TableRow key={query.query_id}><TableCell>{query.query}</TableCell><TableCell>{query.matched_chunk_ids.length} / {query.relevant_chunk_ids.length}</TableCell><TableCell className="max-w-80 break-all text-xs">{query.retrieved_chunk_ids.join(", ")}</TableCell></TableRow>)}</TableBody></Table></>}
      {hasReport && !retrievalReport && <pre className="max-h-96 overflow-auto rounded-md border border-border bg-muted/40 p-3 text-xs leading-5">{JSON.stringify(taskReport, null, 2)}</pre>}
      {!hasReport && <ul className="grid gap-2 text-sm">{task.results.map((result, index) => <li key={index} className={result.success ? "text-foreground" : "text-destructive"}>{(result.file_id && task.file_names?.[result.file_id]) || result.file_id || result.query}: {result.success ? t("Succeeded") : result.error}</li>)}</ul>}
    </section>}
  </div>
}
