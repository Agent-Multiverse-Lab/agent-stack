import { useEffect, useRef, useState } from "react"
import { CalendarClock, ExternalLink, Pause, Pencil, Play, Plus, RefreshCw, Search, Trash2, X, Zap } from "lucide-react"
import { Link, useSearchParams } from "react-router"
import { toast } from "sonner"

import { deleteSchedule, listSchedules, runSchedule, updateSchedule, type Schedule } from "@/api/schedule"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@/components/ui/input-group"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { cn } from "@/lib/utils"
import { stateOf } from "@/pages/schedules/schedule-state"
import { ScheduledAgentEditor } from "@/pages/schedules/ScheduledAgentEditor"
import { ScheduledAgentHistory } from "@/pages/schedules/ScheduledAgentHistory"

const filters = ["All", "Scheduled", "Paused", "Ended"] as const
type Filter = (typeof filters)[number]

function titleOf(item: Schedule) {
  return item.name || item.query.slice(0, 80)
}

function useScheduleLabels() {
  const { t, i18n } = useTranslation()
  const time = (date: string) => new Date(date).toLocaleString(i18n.language, {
    dateStyle: "medium", timeStyle: "short",
  })
  function frequency(minutes: number | null) {
    switch (minutes) {
      case null: return t("Once")
      case 1: return t("Every minute")
      case 60: return t("Every hour")
      case 1440: return t("Every 24 hours")
      case 10080: return t("Every 7 days")
      default: return t("Every {{count}} minutes", { count: minutes })
    }
  }
  return { time, frequency }
}

export default function SchedulesPage() {
  const { t } = useTranslation()
  const { frequency, time } = useScheduleLabels()
  const [params, setParams] = useSearchParams()
  const [items, setItems] = useState<Schedule[]>([])
  const [filter, setFilter] = useState<Filter>("All")
  const [search, setSearch] = useState("")
  const [revision, setRevision] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [editor, setEditor] = useState<Schedule | null | undefined>(undefined)
  const [busy, setBusy] = useState(false)
  const runKeys = useRef(new Map<string, string>())
  const selected = items.find((item) => item.schedule_id === params.get("id"))
  const query = search.trim().toLocaleLowerCase()
  const visible = items.filter((item) =>
    (filter === "All" || stateOf(item) === filter) &&
    (!query || [item.name, item.query, item.thread_title, item.agent_id, item.model_spec, frequency(item.interval_minutes)]
      .some((value) => value?.toLocaleLowerCase().includes(query))))
  const refresh = () => setRevision((value) => value + 1)
  const close = () => setParams({}, { replace: true })

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setLoading(true)
    setError("")
    listSchedules(signal)
      .then((rows) => { if (!signal.aborted) setItems(rows) })
      .catch((cause: unknown) => {
        if (!signal.aborted) setError(cause instanceof Error ? cause.message : t("Load failed"))
      })
      .finally(() => { if (!signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [revision, t])

  function handleSaved(saved: Schedule) {
    setEditor(undefined)
    setSearch("")
    setFilter("All")
    setItems((rows) => rows.some((row) => row.schedule_id === saved.schedule_id)
      ? rows.map((row) => row.schedule_id === saved.schedule_id ? saved : row)
      : [saved, ...rows])
    setParams({ id: saved.schedule_id }, { replace: !!selected })
    refresh()
  }

  async function handleAction(item: Schedule, action: "toggle" | "run" | "delete") {
    const id = item.schedule_id
    setBusy(true)
    try {
      if (action === "delete") {
        await deleteSchedule(id)
        setItems((rows) => rows.filter((row) => row.schedule_id !== id))
        runKeys.current.delete(id)
        close()
        toast.success(t("Schedule deleted"))
      } else if (action === "toggle") {
        const saved = await updateSchedule(id, { enabled: !item.enabled })
        setItems((rows) => rows.map((row) => row.schedule_id === id ? saved : row))
        if (filter !== "All") setFilter("All")
        refresh()
        toast.success(t(saved.enabled ? "Schedule resumed" : "Schedule paused"))
      } else {
        // 响应丢失后沿用同一键，重复点击不会再派发一轮。
        const key = runKeys.current.get(id) ?? crypto.randomUUID()
        runKeys.current.set(id, key)
        const run = await runSchedule(id, key)
        runKeys.current.delete(id)
        if (run.status === "skipped") toast.warning(run.error || t("Skipped"))
        else if (run.status === "failed" || run.status === "cancelled" || run.request_status === "rejected") {
          toast.error(run.error || t("Task action failed"))
        } else toast.success(t(run.status === "dispatching" ? "Submitting…" : "Run submitted"))
        refresh()
      }
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : t("Task action failed"))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex h-full min-w-0 flex-col bg-background text-foreground">
      <header className="flex min-h-12 shrink-0 flex-wrap items-center gap-2 border-b bg-card px-(--page-padding) py-2">
        <h1 className="mr-auto text-[16px] font-semibold">{t("Schedules")}</h1>
        <InputGroup className="order-last w-full sm:order-none sm:max-w-[280px]">
          <InputGroupAddon><Search className="size-3.5" aria-hidden /></InputGroupAddon>
          <InputGroupInput aria-label={t("Search schedules")} placeholder={t("Search schedules")}
            value={search} onChange={(event) => { setSearch(event.target.value); if (selected) close() }} />
          {search && <InputGroupAddon align="inline-end">
            <InputGroupButton size="icon-xs" aria-label={t("Clear search")} onClick={() => setSearch("")}><X aria-hidden /></InputGroupButton>
          </InputGroupAddon>}
        </InputGroup>
        <Button variant="outline" size="icon" aria-label={t("Refresh schedules")} disabled={busy || loading} onClick={refresh}>
          <RefreshCw className={cn(loading && "animate-spin motion-reduce:animate-none")} aria-hidden />
        </Button>
        <Button disabled={busy || loading} onClick={() => setEditor(null)}><Plus aria-hidden />{t("New schedule")}</Button>
      </header>
      {error && <div role="alert" className="flex items-center justify-center gap-3 p-3 text-sm text-destructive">
        {error}<Button variant="outline" size="sm" onClick={refresh}>{t("Retry")}</Button>
      </div>}
      <div className="flex min-h-0 flex-1">
        <section aria-label={t("Schedules")} aria-busy={loading}
          className={cn("min-w-0 overflow-y-auto py-3", selected
            ? "hidden w-[40%] border-r px-3 lg:block"
            : "mx-auto w-full max-w-4xl px-(--page-padding)")}>
          <div role="group" aria-label={t("Schedule status")} className="mb-3 flex flex-wrap gap-1">
            {filters.map((status) => (
              <Button key={status} variant="ghost" aria-pressed={filter === status}
                className="gap-1.5 px-2 text-xs text-muted-foreground aria-pressed:bg-secondary aria-pressed:text-secondary-foreground"
                onClick={() => { setFilter(status); if (selected && status !== "All" && stateOf(selected) !== status) close() }}>
                {t(status)}{" "}
                <span className="tabular-nums">{status === "All" ? items.length : items.filter((item) => stateOf(item) === status).length}</span>
              </Button>
            ))}
          </div>
          {loading && !items.length ? (
            <div role="status" className="flex min-h-60 items-center justify-center gap-2 text-sm text-muted-foreground">
              <Spinner className="motion-reduce:animate-none" />{t("Loading...")}
            </div>
          ) : visible.length ? (
            <ul className="space-y-1">
              {visible.map((item) => (
                <li key={item.schedule_id}>
                  <Button variant="ghost" aria-label={[titleOf(item), t(stateOf(item)), item.agent_id, frequency(item.interval_minutes)].join(", ")}
                    aria-current={selected === item ? "true" : undefined}
                    className="grid h-auto w-full grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-1 px-3 py-3 text-left aria-current:bg-selection aria-current:text-selection-foreground"
                    onClick={() => setParams({ id: item.schedule_id }, { replace: !!selected })}>
                    <span className="truncate font-medium">{titleOf(item)}</span>
                    <span className={cn("text-xs", item.enabled ? "text-success" : "text-muted-foreground")}>{t(stateOf(item))}</span>
                    <span className="col-span-2 flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-muted-foreground">
                      <span className="truncate">{item.agent_id}</span>
                      <span>{frequency(item.interval_minutes)}</span>
                      {item.enabled && item.next_fire_at &&
                        <time dateTime={item.next_fire_at} className="tabular-nums">{t("Next run {{time}}", { time: time(item.next_fire_at) })}</time>}
                    </span>
                    {item.last_error && <span className="col-span-2 truncate text-xs text-destructive">{item.last_error}</span>}
                  </Button>
                </li>
              ))}
            </ul>
          ) : !error && (
            <Empty className="min-h-60">
              <EmptyMedia><CalendarClock className="size-7 text-muted-foreground" aria-hidden /></EmptyMedia>
              <EmptyTitle>{t(items.length ? "No matching schedules" : "No schedules yet")}</EmptyTitle>
              {items.length ? (
                <Button variant="outline" onClick={() => { setSearch(""); setFilter("All") }}>{t("Clear filters")}</Button>
              ) : <EmptyDescription>{t("Create a schedule to send a message to an agent once or at regular intervals.")}</EmptyDescription>}
            </Empty>
          )}
        </section>
        {selected && <ScheduleDetail key={selected.schedule_id} item={selected} disabled={busy || loading} revision={revision}
          onEdit={() => setEditor(selected)} onClose={close} onAction={(action) => handleAction(selected, action)} />}
      </div>
      {editor !== undefined && <ScheduledAgentEditor schedule={editor} onSaved={handleSaved} onClose={() => setEditor(undefined)} />}
    </div>
  )
}

function ScheduleDetail({ item, disabled, revision, onEdit, onClose, onAction }: {
  item: Schedule
  disabled: boolean
  revision: number
  onEdit: () => void
  onClose: () => void
  onAction: (action: "toggle" | "run" | "delete") => Promise<void>
}) {
  const { t } = useTranslation()
  const { frequency, time } = useScheduleLabels()
  const [deleting, setDeleting] = useState(false)
  const state = stateOf(item)
  return (
    <section aria-label={t("Schedule details")} className="min-w-0 flex-1 space-y-5 overflow-y-auto bg-card px-(--page-padding) py-4">
      <header className="flex flex-wrap items-center gap-1 sm:gap-2">
        <span className={cn("mr-auto text-xs", item.enabled ? "text-success" : "text-muted-foreground")}>{t(state)}</span>
        <Button variant="outline" className="max-sm:size-8 max-sm:px-0" aria-label={t("Run now")} title={t("Run now")}
          disabled={disabled || !item.session_available} onClick={() => onAction("run")}>
          <Zap aria-hidden /><span className="max-sm:sr-only">{t("Run now")}</span>
        </Button>
        {state !== "Ended" && <Button variant="outline" className="max-sm:size-8 max-sm:px-0"
          aria-label={t(item.enabled ? "Pause" : "Resume")} title={t(item.enabled ? "Pause" : "Resume")}
          disabled={disabled || (!item.enabled && !item.session_available)} onClick={() => onAction("toggle")}>
          {item.enabled ? <Pause aria-hidden /> : <Play aria-hidden />}
          <span className="max-sm:sr-only">{t(item.enabled ? "Pause" : "Resume")}</span>
        </Button>}
        <Button variant="ghost" size="icon" disabled={disabled || !item.session_available} aria-label={t("Edit schedule")}
          title={t("Edit schedule")} onClick={onEdit}><Pencil aria-hidden /></Button>
        <Button variant="ghost" size="icon" className="text-destructive" disabled={disabled}
          aria-label={t("Delete schedule")} title={t("Delete schedule")} onClick={() => setDeleting(true)}><Trash2 aria-hidden /></Button>
        <Button variant="ghost" size="icon" aria-label={t("Close details")} onClick={onClose}><X aria-hidden /></Button>
      </header>
      <div className="space-y-2 wrap-anywhere">
        <h2 className="text-lg font-semibold">{item.name || t("Task instructions")}</h2>
        <p className="max-h-48 overflow-y-auto text-sm whitespace-pre-wrap">{item.query}</p>
        {item.last_error && <p className="text-sm text-destructive">{item.last_error}</p>}
      </div>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-5 gap-y-2 text-sm wrap-anywhere">
        <dt className="text-muted-foreground">{t("Session")}</dt>
        <dd>{item.session_available ? (
          <Link className="inline-flex max-w-full items-center gap-1 text-primary hover:underline" to={`/c/${encodeURIComponent(item.thread_id)}`}>
            <span className="truncate">{item.thread_title || t("Open session")}</span><ExternalLink className="size-3.5 shrink-0" aria-hidden />
          </Link>
        ) : <span className="text-destructive">{t("Session unavailable")}</span>}</dd>
        <dt className="text-muted-foreground">{t("Agent")}</dt><dd>{item.agent_id}</dd>
        <dt className="text-muted-foreground">{t("Model")}</dt><dd>{item.model_spec || t("Use chat model")}</dd>
        <dt className="text-muted-foreground">{t("Repeat")}</dt><dd>{frequency(item.interval_minutes)}</dd>
        {item.enabled && item.next_fire_at && <>
          <dt className="text-muted-foreground">{t("Next run")}</dt><dd>{time(item.next_fire_at)}</dd>
        </>}
        {item.last_fire_at && <>
          <dt className="text-muted-foreground">{t("Last trigger")}</dt><dd>{time(item.last_fire_at)}</dd>
        </>}
      </dl>
      <div className="border-t pt-4">
        <ScheduledAgentHistory scheduleId={item.schedule_id} threadId={item.thread_id} revision={revision} />
      </div>
      {deleting && <Dialog open onOpenChange={(open) => { if (!disabled) setDeleting(open) }}>
        <DialogContent className="max-w-[min(26rem,94vw)]">
          <DialogHeader>
            <DialogTitle>{t("Delete schedule")}</DialogTitle>
            <DialogDescription className="wrap-anywhere">
              {t("Delete “{{name}}” and its run history? The session and submitted requests will be kept.", { name: titleOf(item) })}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" disabled={disabled} onClick={() => setDeleting(false)}>{t("Cancel")}</Button>
            <Button variant="destructive" disabled={disabled} onClick={() => onAction("delete")}>{t("Delete")}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>}
    </section>
  )
}
