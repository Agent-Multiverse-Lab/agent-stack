import { ChevronDown } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { useTranslation } from "@/i18n"
import { formatTokens, type ContextUsage } from "../context-usage"
import type { HistoryInspection, UsageSummary } from "../message-inspection"

function cacheRate({ observedInput, cache }: UsageSummary) {
  return observedInput ? Math.round(cache / observedInput * 100) + "%" : null
}

function Tokens({ value }: { value: number }) {
  return <span title={value.toLocaleString()}>{formatTokens(value)}</span>
}

function ModelBreakdown({ model, stats }: { model: string | null; stats: UsageSummary }) {
  const { t } = useTranslation()
  const rate = cacheRate(stats)
  return (
    <div className="grid gap-1.5 rounded-lg bg-muted/60 px-2.5 py-2">
      <div className="flex items-baseline justify-between gap-2">
        <strong className="min-w-0 truncate font-medium text-foreground" title={model ?? undefined}>
          {model ?? t("Unknown model")}
        </strong>
        <span className="shrink-0">{t("{{count}} reported calls", { count: stats.calls })}</span>
      </div>
      {stats.calls > 0 && (
        <dl className="flex flex-wrap gap-x-4 gap-y-1 [&_dd]:font-medium [&_dd]:text-foreground">
          <div><dt>{t("Input / output")}</dt><dd><Tokens value={stats.input} /> / <Tokens value={stats.output} /></dd></div>
          {rate && <div title={t("Only calls with cache data are included")}>
            <dt>{t("Cache")}</dt><dd><Tokens value={stats.cache} /> · {rate}</dd>
          </div>}
          {stats.reasoning !== null && <div><dt>{t("Reasoning")}</dt><dd><Tokens value={stats.reasoning} /></dd></div>}
        </dl>
      )}
      {stats.missing > 0 && <span>{t("{{count}} calls without usage", { count: stats.missing })}</span>}
    </div>
  )
}

interface Props {
  usage: ContextUsage
  history: HistoryInspection
  hasEarlier: boolean
}

export function ContextUsagePanel({ usage, history, hasEarlier }: Props) {
  const { t } = useTranslation()
  const { used, limit, ratio, tone } = usage
  const { latest, loaded, summary } = history
  const rate = cacheRate(summary)
  const percent = ratio === null ? "—" : ratio > 0 && ratio < 0.01 ? "<1%" : Math.round(ratio * 100) + "%"
  return (
    <Collapsible className="min-w-0 shrink-0 text-xs text-muted-foreground tabular-nums">
      <CollapsibleTrigger render={<Button variant="ghost" className="grid h-auto w-full grid-cols-1 gap-2 rounded-[10px] border-border px-3 py-2.5 text-left text-xs whitespace-normal text-muted-foreground hover:bg-muted/40 aria-expanded:bg-transparent" />}>
        <span className="flex items-center gap-2">
          <strong className={"mr-auto text-lg leading-none font-semibold " + tone}>{percent}</strong>
          <span>{t("Est. context usage")}</span>
          {used !== null && <span className="shrink-0 font-medium text-foreground">
            <Tokens value={used} />{limit !== null && <> / <Tokens value={limit} /></>}
          </span>}
          <ChevronDown className="size-3.5 -rotate-90 group-aria-expanded/button:rotate-0" />
        </span>
        {ratio !== null ? (
          <span role="progressbar" aria-label={t("Est. context usage")} aria-valuemin={0} aria-valuemax={100}
            aria-valuenow={Number((ratio * 100).toFixed(2))} aria-valuetext={percent}
            className="h-1.5 overflow-hidden rounded-full bg-secondary">
            <span className={"block h-full rounded-full bg-current motion-safe:transition-[width] " + tone} style={{ width: ratio * 100 + "%" }} />
          </span>
        ) : <span>{t(used === null ? "Latest input not reported" : "Summary threshold unavailable")}</span>}
        {summary.calls > 0 && <span className="flex justify-between gap-3">
          <span>{t(hasEarlier || summary.missing ? "Reported tokens (partial)" : "Total tokens")}
            <strong className="block font-medium text-foreground"><Tokens value={summary.total} /></strong>
          </span>
          {rate && <span title={t("Only calls with cache data are included")}>{t("Cache hit rate")}
            <strong className="block font-medium text-foreground">{rate}</strong>
          </span>}
        </span>}
      </CollapsibleTrigger>
      <CollapsibleContent className="mt-2 grid min-w-0 grid-cols-1 gap-2 leading-5">
        {ratio !== null && <p>{t("Last input compared with the agent’s current summary threshold. Older sessions may use a different threshold.")}</p>}
        {ratio !== null && ratio >= 0.85 && (
          <p className="rounded-md bg-warning-muted px-2 py-1 text-warning">{t("Context usage is high. Consider starting a new chat.")}</p>
        )}
        {latest && <div className="flex flex-wrap justify-between gap-1">
          <span>{t("Last call")}</span>
          <span className="text-foreground">{t("Input {{input}} · Output {{output}}", {
            input: latest.input_tokens.toLocaleString(), output: latest.output_tokens.toLocaleString(),
          })}</span>
        </div>}
        {hasEarlier && <p>{t("Only loaded messages are counted. Load earlier messages to include them.")}</p>}
        {loaded.size ? Array.from(loaded, ([model, stats]) => (
          <ModelBreakdown key={model ?? ""} model={model} stats={stats} />
        )) : <p>{t("No usage reported")}</p>}
      </CollapsibleContent>
    </Collapsible>
  )
}
