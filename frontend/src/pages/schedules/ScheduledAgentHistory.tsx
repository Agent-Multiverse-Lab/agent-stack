import { useEffect, useState } from "react"
import { ExternalLink, RefreshCw } from "lucide-react"
import { Link } from "react-router"

import { listOccurrences, type ScheduleOccurrence } from "@/api/schedule"
import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"

const PAGE_SIZE = 10

const statusLabels: Record<string, string> = {
  dispatching: "Submitting…",
  submitted: "Run submitted",
  skipped: "Skipped",
  failed: "Failed",
  cancelled: "Cancelled",
  queued: "Queued",
  dispatched: "Dispatched",
  rejected: "Rejected",
  running: "Running",
  waiting: "Waiting",
  cancel_requested: "Cancelling",
  completed: "Completed",
}

function statusColor(status: string) {
  if (status === "completed") return "text-success"
  if (status === "failed" || status === "rejected") return "text-destructive"
  if (status === "skipped" || status === "waiting") return "text-warning"
  if (status === "cancelled") return "text-muted-foreground"
  return "text-primary"
}

function HistoryRow({ item, threadId }: { item: ScheduleOccurrence; threadId: string }) {
  const { t, i18n } = useTranslation()
  // 已提交只代表派发成功，实际结果以整轮执行状态为准。
  const status = item.turn_status ?? item.request_status ?? item.status
  const canOpen = item.session_available && threadId
  const time = new Date(item.scheduled_for).toLocaleString(i18n.language, {
    dateStyle: "medium", timeStyle: "medium",
  })
  const content = (
    <>
      <span className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="flex flex-wrap items-baseline gap-x-3">
          <span className="font-medium">{t(item.trigger === "manual" ? "Manual run" : "Scheduled run")}</span>
          <span className={statusColor(status)}>{t(statusLabels[status] ?? status)}</span>
        </span>
        <time dateTime={item.scheduled_for} className="text-muted-foreground tabular-nums">{time}</time>
        {item.error && <span className="text-destructive wrap-anywhere">{item.error}</span>}
      </span>
      {canOpen ? (
        <span className="flex items-center gap-1 text-primary">
          {t("Open session")} <ExternalLink className="size-3.5" aria-hidden />
        </span>
      ) : (
        <span className="text-muted-foreground">{t("No linked session")}</span>
      )}
    </>
  )
  const row = "flex items-center gap-3 px-2 py-2.5 text-xs"
  return (
    <li>
      {canOpen ? (
        <Link to={`/c/${encodeURIComponent(threadId)}`}
          className={`${row} rounded-md hover:bg-accent hover:text-accent-foreground focus-visible:ring-2 focus-visible:ring-ring`}>
          {content}
        </Link>
      ) : <div className={row}>{content}</div>}
    </li>
  )
}

interface HistoryProps {
  scheduleId: string
  threadId: string
  revision: number
}

export function ScheduledAgentHistory({ scheduleId, threadId, revision }: HistoryProps) {
  return <HistoryList key={`${scheduleId}:${revision}`} scheduleId={scheduleId} threadId={threadId} />
}

function HistoryList({ scheduleId, threadId }: Omit<HistoryProps, "revision">) {
  const { t } = useTranslation()
  const [request, setRequest] = useState({ offset: 0 })
  const [items, setItems] = useState<ScheduleOccurrence[]>([])
  const [isLoading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const { offset } = request

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setLoading(true)
    setError("")
    listOccurrences(scheduleId, PAGE_SIZE + 1, request.offset, signal).then(
      (rows) => {
        if (signal.aborted) return
        setItems(rows)
        setLoading(false)
      },
      (cause) => {
        if (signal.aborted) return
        setError(cause instanceof Error && cause.message ? cause.message : "Failed to load run history")
        setLoading(false)
      },
    )
    return () => controller.abort()
  }, [scheduleId, request])

  return (
    <section aria-label={t("Run history")} aria-busy={isLoading}>
      <header className="flex items-center justify-between">
        <h3 className="text-sm font-medium">{t("Run history")}</h3>
        <Button type="button" variant="ghost" size="icon-sm" aria-label={t("Refresh run history")}
          disabled={isLoading} onClick={() => setRequest({ offset: 0 })}>
          <RefreshCw aria-hidden />
        </Button>
      </header>
      {isLoading ? (
        <p role="status" className="py-4 text-sm text-muted-foreground">{t("Loading…")}</p>
      ) : error ? (
        <div className="flex items-center justify-between gap-3 py-3">
          <p role="alert" className="text-sm text-destructive wrap-anywhere">{t(error)}</p>
          <Button type="button" variant="outline" size="sm" onClick={() => setRequest({ offset })}>{t("Retry")}</Button>
        </div>
      ) : items.length ? (
        <ul className="divide-y divide-border">
          {items.slice(0, PAGE_SIZE).map((item) => (
            <HistoryRow key={item.occurrence_id} item={item} threadId={threadId} />
          ))}
        </ul>
      ) : (
        <p className="py-4 text-sm text-muted-foreground">{t("No runs yet")}</p>
      )}
      {(offset > 0 || items.length > PAGE_SIZE) && (
        <nav aria-label={t("Run history pages")} className="flex items-center justify-between gap-2 py-2">
          <Button type="button" variant="outline" size="sm" disabled={isLoading || offset === 0}
            onClick={() => setRequest({ offset: offset - PAGE_SIZE })}>{t("Previous page")}</Button>
          <span aria-live="polite" className="text-xs text-muted-foreground tabular-nums">
            {t("Page {{page}}", { page: offset / PAGE_SIZE + 1 })}
          </span>
          <Button type="button" variant="outline" size="sm" disabled={isLoading || !!error || items.length <= PAGE_SIZE}
            onClick={() => setRequest({ offset: offset + PAGE_SIZE })}>{t("Next page")}</Button>
        </nav>
      )}
    </section>
  )
}
