import { useContext, useState } from "react"
import { ChatDiagnostics } from "@/context/ChatDiagnostics"
import { ChevronDown, CircleAlert, Clock3, Copy } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { useTranslation } from "@/i18n"
import type { RunInspection, TimingRecord, UsageSummary } from "../../message-inspection"

const failureHints = new Map([
  ["timeout", "Execution timed out. Try a smaller request."],
  ["unavailable", "The execution service stopped. Try again later."],
  ["save", "The answer could not be saved. Check the conversation before retrying."],
  ["resume", "Could not resume. Check the previous step before retrying."],
])

function duration(ms: number) {
  return ms < 1000 ? `${ms} ms` : `${Number((ms / 1000).toFixed(2))} s`
}

function UsageLine({ summary }: { summary: UsageSummary }) {
  const { t } = useTranslation()
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-1">
      {summary.calls > 0 && <>
        <span className="font-medium text-foreground">{t("{{total}} tokens", { total: summary.total.toLocaleString() })}</span>
        <span>{t("{{count}} reported calls", { count: summary.calls })}</span>
        <span>{t("Input {{input}} · Output {{output}}", { input: summary.input.toLocaleString(), output: summary.output.toLocaleString() })}</span>
        {summary.observedInput > 0 && (
          <span title={t("Only calls with cache data are included")}>
            {t("Cache hits {{rate}}", { rate: (summary.cache / summary.observedInput).toLocaleString(undefined, { style: "percent", maximumFractionDigits: 1 }) })}
          </span>
        )}
        {summary.reasoning !== null && <span>{t("Reported reasoning tokens {{count}}", { count: summary.reasoning })}</span>}
      </>}
      {summary.missing > 0 && <span>{t("{{count}} calls without usage", { count: summary.missing })}</span>}
    </div>
  )
}

function Timeline({ inspection }: { inspection: RunInspection }) {
  const { t } = useTranslation()
  const [filter, setFilter] = useState("All")
  const [feedback, setFeedback] = useState("")
  const { start, end, rows } = inspection
  const filtered = rows.filter(row => filter === "All" || row.kind === filter || (filter === "Failed" && row.status === "Failed"))
  const formatTime = (ms: number | null) => ms == null ? "—" : new Date(ms).toLocaleTimeString(undefined, { hour12: false })
  const copy = async (records: TimingRecord[]) => {
    try {
      await navigator.clipboard.writeText(JSON.stringify(records, null, 2))
      setFeedback("Details copied")
    } catch {
      setFeedback("Could not copy details")
    }
  }
  return (
    <div className="grid min-w-0 gap-2">
      <div className="flex flex-wrap items-center gap-1">
        {["All", "Model", "Tool", "Failed"].map(label => (
          <Button key={label} size="xs" variant={filter === label ? "secondary" : "ghost"}
            aria-pressed={filter === label} onClick={() => { setFilter(label); setFeedback("") }}>
            {t(label)}
          </Button>
        ))}
        <Button className="ml-auto" size="xs" variant="ghost" disabled={!filtered.length} onClick={() => void copy(filtered)}>
          <Copy />{t("Copy visible records")}
        </Button>
      </div>
      {feedback && <span role="status">{t(feedback)}</span>}
      {!filtered.length && <p>{t("No matching records")}</p>}
      <ol className="grid max-h-72 min-w-0 gap-2 overflow-auto">
        {filtered.map(row => {
          const { startedAt, finishedAt, durationMs, usage } = row
          const span = start !== null && end !== null && end > start && startedAt !== null && finishedAt !== null &&
            startedAt >= start && finishedAt <= end && finishedAt > startedAt
            ? { marginLeft: `${100 * (startedAt - start) / (end - start)}%`, width: `${100 * (finishedAt - startedAt) / (end - start)}%` } : null
          return (
            <li key={row.id} className="grid min-w-0 gap-1">
              <div className="flex flex-wrap items-center gap-x-2">
                <span className="font-medium text-foreground">#{row.id} {t(row.tool ?? row.kind)}</span>
                {row.status && <span className={row.status === "Failed" ? "text-destructive" : undefined}>{t(row.status)}</span>}
                <span className="ml-auto">{formatTime(startedAt)}{finishedAt !== null && ` – ${formatTime(finishedAt)}`}</span>
                {durationMs !== null && <span className="text-foreground">{duration(durationMs)}</span>}
                <Button size="icon-xs" variant="ghost" aria-label={t("Copy record {{id}}", { id: row.id })} onClick={() => void copy([row])}><Copy /></Button>
              </div>
              {span && <div aria-hidden="true" className="h-1 overflow-hidden rounded-full bg-border">
                <div className={row.status === "Failed" ? "h-full bg-destructive" : "h-full bg-primary/70"} style={span} />
              </div>}
              {usage && <span>{t("Input {{input}} · Output {{output}}", { input: usage.input_tokens, output: usage.output_tokens })}</span>}
            </li>
          )
        })}
      </ol>
    </div>
  )
}

function Details({ inspection, expanded }: { inspection: RunInspection; expanded: boolean }) {
  const { t } = useTranslation()
  const { start, end, summary, model, loaded } = inspection
  const sum = summary.input + summary.output
  const elapsed = start !== null && end !== null && end >= start ? duration(end - start) : null
  return (
    <Collapsible defaultOpen={expanded} className="min-w-0 text-xs text-muted-foreground tabular-nums">
      <CollapsibleTrigger render={<Button variant="ghost" size="sm" className="max-w-full gap-2 px-1 text-muted-foreground" />}>
        {sum > 0 ? (
          <svg className="size-4 text-primary" viewBox="0 0 16 16" role="img"
            aria-label={t("Input {{input}} · Output {{output}}", { input: summary.input, output: summary.output })}>
            <title>{t("Input {{input}} · Output {{output}}", { input: summary.input, output: summary.output })}</title>
            <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" className="text-muted-foreground/30" strokeWidth="2.5" />
            <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" pathLength="100" strokeWidth="2.5"
              strokeDasharray={`${100 * summary.input / sum} 100`} transform="rotate(-90 8 8)" />
          </svg>
        ) : <Clock3 />}
        {t("Message details")}
        {elapsed && <span>{elapsed}</span>}
        {summary.calls > 0 && (
          <span className="truncate">
            {t(summary.missing ? "{{total}} tokens (partial)" : "{{total}} tokens", { total: summary.total.toLocaleString() })}
          </span>
        )}
        <ChevronDown className="group-aria-expanded/button:rotate-180" />
      </CollapsibleTrigger>
      <CollapsibleContent className="mt-2 grid min-w-0 gap-3 rounded-lg bg-muted/50 p-3 leading-5">
        <div className="grid gap-1">
          <div className="font-medium text-foreground [overflow-wrap:anywhere]">{t("Loaded records for this run")} {model && `· ${model}`}</div>
          {summary.calls || summary.missing ? <UsageLine summary={summary} /> : <span>{t("Usage not reported")}</span>}
          {start !== null && <span>{new Date(start).toLocaleString()}{end !== null && ` – ${new Date(end).toLocaleString()}`}</span>}
        </div>
        <Timeline inspection={inspection} />
        {loaded.size > 0 && (
          <div className="grid gap-1 border-t pt-2">
            <span className="font-medium text-foreground">{t("Loaded history by configured model")}</span>
            {Array.from(loaded, ([name, stats]) => (
              <div key={name ?? ""} className="[overflow-wrap:anywhere]">
                <span>{name ?? t("Unknown model")}</span>
                <UsageLine summary={stats} />
              </div>
            ))}
          </div>
        )}
      </CollapsibleContent>
    </Collapsible>
  )
}

export function MessageInspector({ inspection, status }: { inspection?: RunInspection; status: string | null }) {
  const { t } = useTranslation()
  const { enabled } = useContext(ChatDiagnostics)
  return (
    <>
      {status === "failed" && (
        <div role="alert" className="flex items-start gap-2 rounded-lg bg-destructive-muted px-3 py-2 text-xs leading-5 text-destructive">
          <CircleAlert className="mt-0.5 size-4 shrink-0" />
          <span>{t(failureHints.get(inspection?.failureKind ?? "") ?? "Execution failed. The answer may be incomplete.")}</span>
        </div>
      )}
      {inspection && <Details key={String(enabled)} expanded={enabled} inspection={inspection} />}
    </>
  )
}
