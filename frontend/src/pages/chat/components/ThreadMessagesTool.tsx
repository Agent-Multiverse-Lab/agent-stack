import { ArrowUpRight, History, Search } from "lucide-react"

import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"
import { cn } from "@/lib/utils"
import { threadId } from "../cooperation-tools"
import type { ToolExecutionStatus } from "../types"
import { useOpenSession } from "./CooperationTool"
import { fields, parseJson, text, textBlock } from "./tool-results/tool-output"

interface Props {
  search: boolean
  label: string
  input: Record<string, unknown>
  output: unknown
  status: ToolExecutionStatus
  statusLabel: string
}

// 历史正文只供 Agent 参考，摘要不进入通用参数、进度和结果展开区。
export function ThreadMessagesTool({ search, label, input, output, status, statusLabel }: Props) {
  const { t } = useTranslation()
  const onOpen = useOpenSession()
  const result = fields(parseJson(textBlock(output)))
  const rows = search ? result.items : result.messages
  const failed = status === "error" || (status === "completed" && (
    result.status === "error" || Boolean(result.error) || !Array.isArray(rows) ||
    (!search && input.thread_id !== undefined && result.thread_id !== undefined && input.thread_id !== result.thread_id)
  ))
  const count = !failed && status === "completed" && Array.isArray(rows) ? rows.length : null
  const title = search ? text(input.query).slice(0, 256) : count !== null ? text(result.title).slice(0, 255) : ""
  const id = !search && count !== null && result.thread_id === input.thread_id && typeof result.thread_id === "string"
    ? threadId(result) : ""
  const Icon = search ? Search : History

  return (
    <div className="flex min-h-7 min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
      <span className="inline-flex items-center gap-1.5 text-[13px] font-medium">
        <Icon aria-hidden className={cn("size-3.5", status === "running" && "motion-safe:animate-pulse")} />
        {label}
      </span>
      {title && (id && onOpen ? (
        <Button type="button" size="xs" variant="secondary" className="max-w-full gap-1 px-1.5"
          aria-label={t("Open session {{name}}", { name: title })} onClick={() => onOpen(id)}>
          <span className="truncate" title={title}>{title}</span>
          <ArrowUpRight aria-hidden className="size-3 shrink-0" />
        </Button>
      ) : <span className="min-w-0 max-w-full truncate" title={title}>{title}</span>)}
      <span role="status" className={cn("inline-flex gap-2", failed && "text-destructive")}>
        {count !== null && (
          <span>{count === 1 ? t("1 message") : t("{{count}} messages", { count })}</span>
        )}
        {count !== null && result.truncated === true && <span>{t("This preview is truncated.")}</span>}
        <span className={count !== null ? "sr-only" : undefined}>{failed ? t("Failed") : statusLabel}</span>
      </span>
    </div>
  )
}
