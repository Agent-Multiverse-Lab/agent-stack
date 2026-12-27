import { Button } from "@/components/ui/button"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useTranslation } from "@/i18n"
import { formatTokens, type ContextUsage } from "../context-usage"

interface Props {
  usage: ContextUsage
  open: boolean
  onToggle: () => void
}

export function ContextUsageRing({ usage: { used, limit, ratio, tone }, open, onToggle }: Props) {
  const { t } = useTranslation()
  const hint = used === null ? t("Latest input not reported")
    : limit === null || ratio === null ? t("Last input · {{tokens}} tokens", { tokens: formatTokens(used, 1000) })
      : t("Est. {{percent}}% · {{used}}/{{limit}} of the summary threshold", {
          percent: (ratio * 100).toFixed(1), used: formatTokens(used, 1000), limit: formatTokens(limit, 1000),
        })
  return (
    <Tooltip>
      <TooltipTrigger delay={150} render={
        <Button type="button" variant="ghost" size="icon-sm" className="size-[26px] rounded-md"
          aria-label={t("Context usage")} aria-expanded={open} aria-controls={open ? "chat-workspace-panel" : undefined}
          onClick={onToggle} />
      }>
        <svg className={"size-4 " + tone} viewBox="0 0 16 16" fill="none" strokeWidth={2} aria-hidden>
          <circle cx={8} cy={8} r={6} className="stroke-muted-foreground/30" strokeDasharray={ratio === null ? "2 2" : undefined} />
          {ratio !== null && ratio > 0 && (
            <circle cx={8} cy={8} r={6} stroke="currentColor" pathLength={100} strokeLinecap="round"
              transform="rotate(-90 8 8)" strokeDasharray={100} strokeDashoffset={100 * (1 - ratio)}
              className="motion-safe:transition-[stroke-dashoffset] motion-safe:duration-300" />
          )}
        </svg>
      </TooltipTrigger>
      <TooltipContent>{hint}</TooltipContent>
    </Tooltip>
  )
}
