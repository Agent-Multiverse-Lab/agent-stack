import { useCallback, useEffect, useState } from "react"
import { ChevronLeft, ChevronRight, ListChecks, RefreshCw, Search } from "lucide-react"

import { getTaskCounts, listTasks } from "@/api/tasks"
import type { TaskCounts, TaskOperation, TaskStatus } from "@/api/tasks"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet"
import { SidebarMenuButton } from "@/components/ui/sidebar"
import { useTranslation } from "@/i18n"
import { TaskDetails, type Selection } from "./TaskDetails"
import { TaskSummary, operations, statuses } from "./TaskSummary"
import { useTaskQuery } from "./useTaskQuery"

const pageSize = 20
const loadCounts = (signal: AbortSignal) => getTaskCounts({}, signal)
const activeCount = (counts: TaskCounts) => (counts.pending ?? 0) + (counts.running ?? 0)
const hasActive = (counts: TaskCounts) => activeCount(counts) > 0

export function BackgroundJobsDrawer() {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const summary = useTaskQuery(loadCounts, hasActive, !open)
  const count = activeCount(summary.data ?? {})
  return (
    <Sheet open={open} onOpenChange={setOpen}>
      <SidebarMenuButton render={<SheetTrigger />} tooltip={t("Task center")} aria-label={t("Task center")}>
        <ListChecks />
        <span>{t("Task center")}</span>
        {count > 0 && <span className="ml-auto rounded-sm bg-secondary px-1.5 text-xs text-secondary-foreground group-data-[collapsible=icon]:hidden">{count}</span>}
      </SidebarMenuButton>
      <SheetContent className="gap-0 data-[side=right]:w-full data-[side=right]:max-w-xl">
        <SheetHeader className="gap-1 px-5 pt-4 pb-3 pr-12">
          <SheetTitle className="text-lg">{t("Task center")}</SheetTitle>
          <SheetDescription className="text-xs">{t("Track your knowledge base tasks. Processed items include failures.")}</SheetDescription>
        </SheetHeader>
        {open && <TaskBrowser />}
      </SheetContent>
    </Sheet>
  )
}

function TaskBrowser() {
  const { t } = useTranslation()
  const [selected, setSelected] = useState<Selection>()
  const [input, setInput] = useState("")
  const [q, setQuery] = useState("")
  const [operation, setOperation] = useState<TaskOperation>()
  const [status, setStatus] = useState<TaskStatus>()
  const [page, setPage] = useState(0)

  useEffect(() => {
    if (input.trim() === q) return
    const timer = setTimeout(() => { setQuery(input.trim()); setPage(0) }, 300)
    return () => clearTimeout(timer)
  }, [input, q])

  const loadList = useCallback((signal: AbortSignal) =>
    listTasks({ q, operation, status, limit: pageSize, offset: page * pageSize }, signal), [q, operation, status, page])
  const loadSummary = useCallback((signal: AbortSignal) => getTaskCounts({ q, operation }, signal), [q, operation])
  const list = useTaskQuery(loadList, undefined, !selected)
  const summary = useTaskQuery(loadSummary, undefined, !selected)
  const counts = summary.data
  const total = counts && (status ? counts[status] ?? 0 : Object.values(counts).reduce((sum, n) => sum + n, 0))
  const pages = total === undefined ? undefined : Math.max(1, Math.ceil(total / pageSize))
  const error = list.error ?? summary.error

  if (selected) return <TaskDetails selection={selected} onSelect={setSelected} />

  function refresh() {
    list.refresh()
    summary.refresh()
  }

  return (
    <>
      <div className="grid gap-2 px-5 pb-3">
        <div className="relative">
          <Search className="pointer-events-none absolute top-2 left-3 size-4 text-muted-foreground" />
          <Input type="search" maxLength={128} value={input} onChange={e => setInput(e.target.value)}
            className="pl-9" aria-label={t("Search tasks")} placeholder={t("Task ID, knowledge base ID or name")} />
        </div>
        <div className="flex min-w-0 items-center gap-2">
          <Select value={status ?? "all"} onValueChange={value => {
            setStatus(value === "all" ? undefined : value as TaskStatus)
            setPage(0)
          }}>
            <SelectTrigger aria-label={t("Status")} className="min-w-0 flex-1">
              <SelectValue>{status ? t(statuses[status]) : t("All statuses")}{total !== undefined && ` (${total})`}</SelectValue>
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{t("All statuses")}</SelectItem>
              {Object.entries(statuses).map(([key, label]) =>
                <SelectItem key={key} value={key}>{t(label)}{counts && ` (${counts[key as TaskStatus] ?? 0})`}</SelectItem>)}
            </SelectContent>
          </Select>
          <Select value={operation ?? "all"} onValueChange={value => {
            setOperation(value === "all" ? undefined : value as TaskOperation)
            setPage(0)
          }}>
            <SelectTrigger aria-label={t("Task type")} className="min-w-0 flex-1">
              <SelectValue>{operation ? t(operations[operation]) : t("All Types")}</SelectValue>
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{t("All Types")}</SelectItem>
              {Object.entries(operations).map(([key, label]) => <SelectItem key={key} value={key}>{t(label)}</SelectItem>)}
            </SelectContent>
          </Select>
          <Button variant="outline" size="icon" aria-label={t("Refresh")} onClick={refresh} disabled={list.loading || summary.loading}>
            <RefreshCw className={list.loading ? "motion-safe:animate-spin" : ""} />
          </Button>
        </div>
        {error !== undefined && <p role="alert" className="break-all text-sm text-destructive">{error || t("Failed to load tasks")}</p>}
      </div>
      <div key={JSON.stringify([q, status, operation, page])} className="min-h-0 flex-1 overflow-y-auto px-3">
        {list.data?.map(task =>
          <Button key={task.task_id} variant="ghost" className="h-auto w-full justify-start px-2 py-3 text-left whitespace-normal focus-visible:ring-inset"
            onClick={() => setSelected({ id: task.task_id, name: task.kb_name })}>
            <TaskSummary task={task} name={task.kb_name} />
            <ChevronRight className="text-muted-foreground" />
          </Button>)}
        {!list.data?.length && list.error === undefined &&
          <p role="status" className="py-12 text-center text-muted-foreground">
            {list.loading ? t("Loading tasks…") : (q || operation || status || page) ? t("No matching tasks") : t("No tasks yet")}
          </p>}
      </div>
      {(page > 0 || (pages ?? 1) > 1 || (pages === undefined && list.data?.length === pageSize)) &&
        <div className="flex items-center justify-center gap-4 p-3 text-xs">
          <Button variant="ghost" size="icon-sm" aria-label={t("Previous page")} disabled={!page} onClick={() => setPage(page - 1)}><ChevronLeft /></Button>
          {pages && page < pages ? t("Page {{page}} of {{count}}", { page: page + 1, count: pages }) : page + 1}
          <Button variant="ghost" size="icon-sm" aria-label={t("Next page")} disabled={pages ? page + 1 >= pages : list.data?.length !== pageSize}
            onClick={() => setPage(page + 1)}><ChevronRight /></Button>
        </div>}
    </>
  )
}
