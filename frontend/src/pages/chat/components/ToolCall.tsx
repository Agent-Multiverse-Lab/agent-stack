import { useMemo, useState } from "react"
import { Check, ChevronsUpDown, LoaderCircle, Pause, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"
import { toolLabels } from "@/pages/chat/tool-labels"
import { cooperationAction } from "@/pages/chat/cooperation-tools"
import { CooperationTool } from "./CooperationTool"
import { SkillSessionTool } from "./SkillSessionTool"
import { ThreadMessagesTool } from "./ThreadMessagesTool"
import { RememberMemoryTool } from "./RememberMemoryTool"
import type { ToolCallBlock, ToolExecutionStatus } from "@/pages/chat/types"
import { ocrSummary } from "./tool-results/OcrParseFileTool"
import { formatValue, ToolDetails } from "./tool-results/ToolDetails"
import { commandFooter, fields, parseJson, text, textBlock, toolSummary } from "./tool-results/tool-output"

const statusLabels: Record<ToolExecutionStatus, string> = {
  pending: "In progress",
  running: "In progress",
  completed: "Completed",
  error: "Failed",
  cancelled: "Cancelled",
  interrupted: "Interrupted",
  stopped: "Stopped",
}

const isToolExecutionStatus = (value: string): value is ToolExecutionStatus =>
  Object.prototype.hasOwnProperty.call(statusLabels, value)

interface ToolCallProps {
  runId?: string
  block?: ToolCallBlock
  event?: Record<string, unknown>
}

export function ToolCall({ block, event, runId }: ToolCallProps) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)

  const rawStatus = block?.status ?? String(event?.status ?? "pending")
  const status: ToolExecutionStatus = isToolExecutionStatus(rawStatus)
    ? rawStatus
    : "pending"

  const rawName =
    block?.name ?? (typeof event?.name === "string" ? event.name : t("Tool"))
  const action = cooperationAction(rawName)
  const label = toolLabels.get(rawName)
  const name = label ? t(label) : rawName
  const statusLabel = t(statusLabels[status])

  const rawOutput = block?.output !== undefined ? block.output : event?.output
  const wrapper = fields(rawOutput)
  const output = "content" in wrapper && !(rawName === "web_fetch" && wrapper.url)
    ? wrapper.content
    : rawOutput
  const isSearch = rawName === "web_search" || rawName === "knowledge_search" || rawName === "web_fetch"
  const structured = isSearch && !wrapper.error ? fields(wrapper.artifact).structured_content : undefined

  const rawProgress =
    block?.progress !== undefined
      ? block.progress
      : Array.isArray(event?.output_deltas)
        ? event.output_deltas.map(formatValue).join("")
        : ""

  const error = block?.error ?? event?.error ?? ("content" in wrapper ? wrapper.error : undefined)
    ?? (rawName === "ocr_parse_file" && wrapper.status === "error" ? text(output) : undefined)
  const args = block?.args !== undefined ? block.args : event?.args

  const input = useMemo(() => fields(parseJson(args)), [args])
  const completed = status === "completed" && !error && wrapper.status !== "error"
  const summary = useMemo(() => (
    rawName === "ocr_parse_file" ? ocrSummary(input, completed ? output : undefined) : toolSummary(rawName, input)
  ).slice(0, 240), [rawName, input, completed, output])
  const exitCode = rawName === "execute" && completed
    ? commandFooter(text(textBlock(output)))?.[2] : undefined
  const commandFailed = exitCode !== undefined && exitCode !== "0"
  const description = commandFailed ? `${summary} · ${t("Execution failed")} (${exitCode})` : summary
  const sections = [
    { label: "Arguments", value: args },
    { label: "Progress", value: rawProgress || undefined },
    { label: "Output", value: error && error === output ? undefined : output },
    { label: "Error", value: error },
  ].filter((item) => item.value !== undefined)

  if (rawName === "search_thread_messages" || rawName === "read_thread_messages") {
    return <ThreadMessagesTool search={rawName === "search_thread_messages"} label={name} input={input} output={output}
      status={status === "completed" && !completed ? "error" : status} statusLabel={statusLabel} />
  }

  const renderStatusIcon = () => {
    if (status === "completed" && !commandFailed) {
      return (
        <Check
          className="size-3.5 motion-safe:zoom-in-75 text-muted-foreground/70"
          strokeWidth={2.2}
          aria-hidden="true"
        />
      )
    }
    if (status === "error" || commandFailed) {
      return (
        <X
          className="size-3.5 text-destructive/80"
          strokeWidth={2.2}
          aria-hidden="true"
        />
      )
    }
    if (
      status === "cancelled" ||
      status === "interrupted" ||
      status === "stopped"
    ) {
      return (
        <Pause
          className="size-3.5 text-warning/80"
          strokeWidth={2.2}
          aria-hidden="true"
        />
      )
    }
    return (
      <LoaderCircle
        className="size-3.5 motion-safe:animate-spin text-muted-foreground/60"
        strokeWidth={2}
        aria-hidden="true"
      />
    )
  }

  if (rawName === "install_skill" || rawName === "mark_for_improvement") {
    return <SkillSessionTool key={rawName + ":" + text(fields(parseJson(textBlock(output))).id)}
      action={rawName} input={input} output={output} status={status} statusLabel={statusLabel}
      error={error || wrapper.status === "error"} />
  }

  return (
    <div className="w-full min-w-0">
      {rawName === "remember_memory" ? (
        <RememberMemoryTool args={input} output={output} error={error}
          status={wrapper.status === "error" ? "error" : status} statusLabel={statusLabel}
          open={open} onToggle={() => setOpen((current) => !current)} />
      ) : action ? (
        <CooperationTool
          runId={runId ?? (typeof event?.run_id === "string" ? event.run_id : undefined)}
          action={action} name={rawName} label={name} args={args} output={output}
          status={status} statusLabel={statusLabel} open={open} onToggle={() => setOpen((current) => !current)}
        />
      ) : (
        <Button
          type="button"
          variant="ghost"
          aria-label={`${name} ${statusLabel}`}
          aria-description={description || undefined}
          aria-expanded={open}
          onClick={() => setOpen((current) => !current)}
          className="flex h-7 w-full cursor-pointer items-center justify-start gap-2 rounded-md p-0 text-left font-normal hover:bg-transparent hover:text-inherit active:bg-transparent aria-expanded:bg-transparent aria-expanded:text-inherit focus-visible:ring-2 focus-visible:ring-ring/25"
        >
          <span
            className="flex size-3.5 shrink-0 items-center justify-center text-muted-foreground/60"
            data-tool-status-icon={status}
            aria-hidden="true"
          >
            {renderStatusIcon()}
          </span>
          <span className="truncate text-[13px] font-medium text-muted-foreground/90">
            {name}
          </span>
          {summary && (
            <span className="min-w-0 max-w-[55%] truncate font-mono text-xs text-muted-foreground" title={description}>
              {summary}
            </span>
          )}
          <span className="text-muted-foreground/30 select-none" aria-hidden="true">
            |
          </span>
          <span
            className="min-w-0 flex-1 truncate text-[12px] text-muted-foreground/60"
            aria-live="polite"
            aria-atomic="true"
          >
            {commandFailed
              ? <span className="text-destructive">{t("Execution failed")} ({exitCode})</span>
              : statusLabel}
          </span>
          <ChevronsUpDown
            className="size-3.5 shrink-0 text-muted-foreground/50 ml-auto"
            aria-hidden="true"
          />
        </Button>
      )}

      <div
        className="grid transition-[grid-template-rows,opacity] duration-200 motion-reduce:transition-none"
        style={{
          gridTemplateRows: open && sections.length > 0 ? "1fr" : "0fr",
          opacity: open && sections.length > 0 ? 1 : 0,
        }}
      >
        <div className="overflow-hidden">
          {open && sections.length > 0 && (
            <ToolDetails
              image={block?.imagePreview}
              name={rawName}
              args={input}
              output={structured ?? output}
              completed={completed}
              sections={sections}
            />
          )}
        </div>
      </div>
    </div>
  )
}
