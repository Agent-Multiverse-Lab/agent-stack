import type { TaskOperation, TaskStatus, TaskView } from "@/api/tasks"
import { Badge } from "@/components/ui/badge"
import { useTranslation } from "@/i18n"

export const operations = {
  parse: "Parse", index: "Index", extract: "Graph extraction", delete: "Delete file",
  evaluate: "Retrieval evaluation", benchmark: "Generate dataset", evaluation_run: "Run evaluation",
} satisfies Record<TaskOperation, string>

export const statuses = {
  pending: "Pending", running: "Running", completed: "Completed", failed: "Failed", cancelled: "Cancelled",
} satisfies Record<TaskStatus, string>

const stages: Record<string, string> = {
  ...operations, queued: "Queued", downloading: "Downloading", parsing: "Parsing", assets: "Processing assets",
  saving: "Saving", chunking: "Chunking", embedding: "Generating embeddings", indexing: "Indexing", extracting: "Extracting",
}

export function isActive(task: TaskView) {
  return task.status === "running" || task.status === "pending"
}

export function taskTime(value: string | null) {
  return value ? new Date(value).toLocaleString() : "—"
}

export function TaskSummary({ task, name, detail = false }: { task: TaskView; name: string; detail?: boolean }) {
  const { t } = useTranslation()
  const active = isActive(task)
  const percent = task.total ? Math.min(100, Math.round(task.completed / task.total * 100)) : 0
  const variant = task.status === "failed" || task.failed ? "destructive"
    : task.status === "completed" ? "success" : active ? "secondary" : "outline"
  const filename = task.file_names[task.file_ids[0]]
  return (
    <span className="grid w-full min-w-0 gap-1.5">
      <span className="flex items-center justify-between gap-2">
        <span className={detail ? "font-medium wrap-anywhere" : "truncate font-medium"}>
          {t(operations[task.operation as TaskOperation] ?? task.operation)}
          {filename && ` · ${filename}`}
          {filename && task.file_ids.length > 1 && ` +${task.file_ids.length - 1}`}
        </span>
        <Badge variant={variant}>{active && task.cancel_requested ? t("Cancelling") : t(statuses[task.status])}</Badge>
      </span>
      <span className="truncate text-xs text-muted-foreground">{name} · #{task.task_id.slice(0, 8)} · {taskTime(task.created_at)}</span>
      {active && <progress className="h-1 w-full appearance-none overflow-hidden rounded-full bg-muted [&::-moz-progress-bar]:bg-primary [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary" aria-label={t("Task progress")} max={100} value={percent} />}
      <span className="flex flex-wrap justify-between gap-x-2 text-xs tabular-nums">
        <span>{task.completed} / {task.total} {active && ` · ${percent}% · ${t(stages[task.stage] ?? task.stage)}`}</span>
        <span className={task.failed ? "text-destructive" : "text-muted-foreground"}>
          {t("{{succeeded}} succeeded · {{failed}} failed", { succeeded: task.completed - task.failed, failed: task.failed })}
        </span>
      </span>
      {!detail && task.error && <span className="line-clamp-2 break-all text-xs text-destructive">{task.error}</span>}
    </span>
  )
}
