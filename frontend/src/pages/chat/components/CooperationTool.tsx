import { createContext, useContext, useState, type ReactNode } from "react"
import { ArrowUpRight, Ban, ChevronRight, CirclePlus, Clock, List, ListChecks, Send, Workflow } from "lucide-react"

import type { CooperationSession } from "@/api/cooperation"
import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"
import { cn } from "@/lib/utils"
import { cooperationReceipts, cooperationSummary } from "../cooperation-tools"
import type { ChatRenderItem, ToolExecutionStatus } from "../types"

interface Navigation {
  sessions: CooperationSession[]
  onOpen: (threadId: string) => void
}

const NavigationContext = createContext<Navigation | null>(null)
const ReceiptsContext = createContext(cooperationReceipts([]))

export function CooperationToolProvider({ children, ...navigation }: Navigation & { children: ReactNode }) {
  return <NavigationContext.Provider value={navigation}>{children}</NavigationContext.Provider>
}

export function useOpenSession() {
  return useContext(NavigationContext)?.onOpen
}

export function CooperationReceipts({ children, items }: { children: ReactNode; items: ChatRenderItem[] }) {
  return <ReceiptsContext.Provider value={cooperationReceipts(items)}>{children}</ReceiptsContext.Provider>
}

const icons = {
  create: CirclePlus, submit: Workflow, message: Send, wait: Clock,
  list: List, agents: List, result: ListChecks, cancel: Ban,
}

const outcomes = new Map([
  ["failed", "Failed"], ["rejected", "Failed"], ["cancelled", "Cancelled"],
  ["cancel_requested", "Stopping"], ["queued", "Queued"], ["waiting", "Waiting"],
])

interface Props {
  action: keyof typeof icons
  runId?: string
  name: string
  label: string
  args?: unknown
  output?: unknown
  status: ToolExecutionStatus
  statusLabel: string
  open: boolean
  onToggle: () => void
}

export function CooperationTool(props: Props) {
  const { t } = useTranslation()
  const navigation = useContext(NavigationContext)
  const receipts = useContext(ReceiptsContext)
  const [showAll, setShowAll] = useState(false)
  const { action, status, label, open, onToggle } = props
  const { targets, timedOut, pendingName, count } = cooperationSummary(props, navigation?.sessions ?? [], receipts)
  const parked = status === "interrupted" && props.runId && navigation?.sessions.some((session) =>
    session.run_id === props.runId && session.status === "waiting" && session.waiting_for === "cooperation")
  const waiting = action === "wait" && (status === "running" || status === "pending" || parked)
  const statusLabel = timedOut ? t("Wait timed out") : waiting ? t("Waiting") : props.statusLabel
  const Icon = icons[action]
  const visible = showAll ? targets : targets.slice(0, 3)

  return (
    <div className="flex min-h-7 min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-muted-foreground">
      <Button type="button" variant="ghost" size="xs" aria-expanded={open} onClick={onToggle}
        aria-label={`${label} ${statusLabel}`}
        className="max-w-full gap-1.5 px-0.5 text-[13px] text-muted-foreground hover:text-foreground">
        <Icon aria-hidden className={cn("size-3.5", status === "running" && "motion-safe:animate-pulse")} />
        <span className="truncate">{label}</span>
        <ChevronRight aria-hidden className={cn("size-3 opacity-70", open && "rotate-90")} />
      </Button>
      {count !== null && action === "list" && <span>{t("{{count}} sessions", { count })}</span>}
      {count !== null && action === "agents" && <span>{t("{{count}} agents", { count })}</span>}
      {pendingName && <span className="max-w-full truncate">{pendingName}</span>}
      {visible.map(({ id, name, path, status: taskStatus }) => {
        const outcome = outcomes.get(taskStatus)
        const content = (
          <>
            <span className="truncate">{name}</span>
            {outcome && (
              <span className={cn("shrink-0 text-[11px] text-muted-foreground", outcome === "Failed" && "text-destructive")}>
                {t(outcome)}
              </span>
            )}
          </>
        )
        return navigation ? (
          <Button key={id} type="button" variant="secondary" size="xs"
            className="max-w-full rounded-md px-1.5 font-medium hover:text-primary"
            title={path || name} aria-label={t("Open session {{name}}", { name })}
            aria-description={outcome ? t(outcome) : undefined}
            onClick={() => navigation.onOpen(id)}>
            {content}
            <ArrowUpRight aria-hidden className="size-3 text-muted-foreground" />
          </Button>
        ) : <span key={id} className="flex min-w-0 gap-1">{content}</span>
      })}
      {targets.length > 3 && (
        <Button type="button" variant="ghost" size="xs" aria-expanded={showAll}
          onClick={() => setShowAll((all) => !all)} className="px-1 text-xs text-muted-foreground">
          {showAll ? t("Show fewer sessions") : t("Show {{count}} more", { count: targets.length - visible.length })}
        </Button>
      )}
      <span aria-live="polite" className={cn("shrink-0", status === "completed" && !timedOut && "sr-only",
        status === "error" && "text-destructive", timedOut && "text-warning")}>
        {statusLabel}
      </span>
    </div>
  )
}
