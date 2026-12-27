import { BookMarked, ChevronRight, LoaderCircle, XCircle } from "lucide-react"
import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"
import { cn } from "@/lib/utils"
import type { ToolExecutionStatus } from "@/pages/chat/types"
import { fields, parseJson, text, textBlock } from "./tool-results/tool-output"

interface Props {
  args: Record<string, unknown>
  output: unknown
  error: unknown
  status: ToolExecutionStatus
  statusLabel: string
  open: boolean
  onToggle: () => void
}

export function RememberMemoryTool({ args, output, error, status, statusLabel, open, onToggle }: Props) {
  const { t } = useTranslation()
  const result = fields(parseJson(textBlock(output)))
  const content = Array.from(text(args.content).replace(/\s+/g, " ").trim())
  const preview = content.slice(0, 60).join("") + (content.length > 60 ? "…" : "")
  const correction = Boolean(text(args.replaces))
  const failed = status === "error" || result.status === "error" || Boolean(result.error || error)
  const done = status === "completed" && !failed && (result.status === "updated" || result.status === "unchanged")
  const pending = status === "running" || status === "pending"
  const Icon = failed ? XCircle : pending ? LoaderCircle : BookMarked
  const start = result.start_line
  const end = result.end_line
  const lines = done && typeof start === "number" && typeof end === "number" &&
    Number.isSafeInteger(start) && Number.isSafeInteger(end) && start > 0 && end >= start
    ? start === end ? String(start) : `${start}–${end}` : ""
  const size = typeof result.size === "number" && Number.isSafeInteger(result.size) && result.size >= 0
    ? `${result.size} B` : ""
  const meta = [text(result.path), lines && t("Lines {{range}}", { range: lines }), size].filter(Boolean).join(" · ")
  const outcome = result.status === "unchanged"
    ? t("Already remembered. No changes made.")
    : t(correction ? "Memory corrected" : "Memory appended")
  const detail = text(result.error) || text(error) || text(textBlock(output))

  return (
    <div className="min-w-0 text-xs text-muted-foreground">
      <Button type="button" variant="ghost" size="xs" aria-expanded={open} onClick={onToggle}
        aria-label={`${t("Update memory")} ${failed ? t("Failed") : statusLabel}`}
        className="h-auto min-h-7 w-full justify-start gap-1.5 px-0.5 font-normal">
        <Icon aria-hidden className={cn("size-3.5", failed && "text-destructive", pending && !failed && "motion-safe:animate-spin")} />
        <span className="shrink-0 text-[13px] font-medium">{t("Update memory")}</span>
        {preview && <span className="min-w-0 truncate">{preview}</span>}
        {correction && <span className="rounded bg-muted px-1 text-[11px]">{t("Correction")}</span>}
        {lines && <span className="font-mono">L{lines}</span>}
        <ChevronRight aria-hidden className={cn("ml-auto size-3", open && "rotate-90")} />
      </Button>
      <div className="ml-1.5 grid gap-0.5 border-l border-border py-1 pl-3 wrap-anywhere" aria-live="polite">
        {failed ? <span className="text-destructive">{t("Memory update failed")}{detail && ` · ${detail}`}</span>
          : done ? <>
            <span className="text-foreground">{outcome}</span>
            {meta && <span className="tabular-nums">{meta}</span>}
          </> : <span>{status === "completed" ? t("Memory update not confirmed") : statusLabel}</span>}
      </div>
    </div>
  )
}
