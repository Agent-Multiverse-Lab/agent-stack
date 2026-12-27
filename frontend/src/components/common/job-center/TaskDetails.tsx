import { useCallback, useEffect, useRef, useState } from "react"
import { ArrowLeft, RefreshCw } from "lucide-react"
import { getTask, updateTask, type TaskDetail } from "@/api/tasks"
import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"
import { isActive, TaskSummary, taskTime } from "./TaskSummary"
import { useTaskQuery } from "./useTaskQuery"

export type Selection = { id: string; name: string; receipt?: TaskDetail }

export function TaskDetails({ selection, onSelect }: {
  selection: Selection
  onSelect: (value?: Selection) => void
}) {
  const { t } = useTranslation()
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [error, setError] = useState("")
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  const load = useCallback((signal: AbortSignal) => getTask(selection.id, signal), [selection])
  const query = useTaskQuery(load, isActive, !busy)
  const task = query.data ?? (query.error === undefined ? selection.receipt : undefined)
  const processed = new Set(task?.results.map(result => result.file_id))
  const unprocessed = task?.file_ids.filter(id => !processed.has(id))
  const canRetry = task?.operation === "parse" && ["failed", "cancelled"].includes(task.status)
    && task.total > task.completed - task.failed

  async function submit(action: "cancel" | "retry") {
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError("")
    setConfirm(false)
    try {
      const receipt = await updateTask(selection.id, action, controller.signal)
      if (!controller.signal.aborted) onSelect({ id: receipt.task_id, name: selection.name, receipt })
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : t("Task action failed"))
    } finally {
      request.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 px-5 pb-5">
      <div className="flex items-center justify-between">
        <Button variant="ghost" size="sm" disabled={busy} onClick={() => onSelect()}><ArrowLeft />{t("Back to tasks")}</Button>
        <Button variant="ghost" size="sm" disabled={busy || query.loading} onClick={() => { setError(""); query.refresh() }}>
          <RefreshCw />{t("Refresh")}
        </Button>
      </div>
      {error && <p role="alert" className="break-all text-destructive">{error}</p>}
      {query.error !== undefined && <p role="alert" className="break-all text-destructive">{query.error || t("Failed to load tasks")}</p>}
      {!task && query.loading && <p role="status">{t("Loading tasks…")}</p>}
      {task && <div key={task.task_id} className="min-h-0 space-y-4 overflow-y-auto">
        <TaskSummary task={task} name={selection.name} detail />
        {isActive(task) && (confirm && !task.cancel_requested
          ? <div className="space-y-2 text-sm">
              <p>{t("Cancel remaining work? The current file or sample may finish first.")}</p>
              <div className="flex flex-wrap gap-2">
                <Button variant="outline" onClick={() => setConfirm(false)}>{t("Keep running")}</Button>
                <Button variant="destructive" disabled={busy} onClick={() => submit("cancel")}>{t("Cancel task")}</Button>
              </div>
            </div>
          : <Button variant="outline" disabled={busy || task.cancel_requested} onClick={() => setConfirm(true)}>
              {task.cancel_requested ? t("Cancelling") : t("Cancel remaining")}
            </Button>)}
        {canRetry && <Button disabled={busy} onClick={() => submit("retry")}>{t("Retry failed parses")}</Button>}
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-xs wrap-anywhere [&>dt]:text-muted-foreground">
          <dt>{t("Task ID")}</dt><dd>{task.task_id}</dd>
          <dt>{t("Knowledge base ID")}</dt><dd>{task.kb_id}</dd>
          <dt>{t("Submitted")}</dt><dd>{taskTime(task.created_at)}</dd>
          <dt>{t("Started")}</dt><dd>{taskTime(task.started_at)}</dd>
          <dt>{t("Finished")}</dt><dd>{taskTime(task.finished_at)}</dd>
          {task.started_at && task.finished_at && <>
            <dt>{t("Duration")}</dt>
            <dd>{t("{{seconds}} s", { seconds: Math.max(0, Date.parse(task.finished_at) - Date.parse(task.started_at)) / 1000 })}</dd>
          </>}
          <dt>{t("Attempts")}</dt><dd>{task.attempts}</dd>
        </dl>
        {task.error && <p className="whitespace-pre-wrap wrap-anywhere text-destructive">{task.error}</p>}
        <section className="grid grid-cols-1 gap-2">
          <h3 className="font-medium">{t("Task results")}</h3>
          {task.completed < task.total && <p className="text-xs text-muted-foreground">
            {t("{{count}} unprocessed", { count: task.total - task.completed })}
          </p>}
          {unprocessed?.map(id => <p key={id} className="wrap-anywhere text-xs text-muted-foreground">{task.file_names[id] || id}</p>)}
          {!task.results.length && !task.report && !unprocessed?.length && <p className="text-muted-foreground">{t("No results yet")}</p>}
          {task.results.map((result, i) => {
            const file = typeof result.file_id === "string" ? result.file_id : ""
            return <div key={i} className="grid gap-1 wrap-anywhere text-sm">
              <span>{task.file_names[file] || file || String(result.query ?? `#${i + 1}`)}</span>
              <span className={result.success ? "text-xs text-success" : "text-xs text-destructive"}>
                {result.success ? t("Succeeded") : String(result.error || t("Failed"))}
              </span>
            </div>
          })}
          {task.report && <pre className="min-w-0 overflow-auto rounded-lg bg-muted p-3 text-xs text-muted-foreground">{JSON.stringify(task.report, null, 2)}</pre>}
        </section>
      </div>}
    </div>
  )
}
