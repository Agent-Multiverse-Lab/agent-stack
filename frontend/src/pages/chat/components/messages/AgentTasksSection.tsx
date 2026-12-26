import { useState } from "react"
import { Check, ChevronsUpDown, ListTodo, LoaderCircle } from "lucide-react"
import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"
import type { AgentTodoItem } from "@/pages/chat/types"

interface AgentTasksSectionProps {
  todos: AgentTodoItem[]
}

export function AgentTasksSection({ todos }: AgentTasksSectionProps) {
  const { t } = useTranslation()
  const [manualOpen, setManualOpen] = useState<Record<string, boolean>>({})

  if (!todos.length) return null

  const completedCount = todos.filter((item) => item.status === "completed").length
  const allCompleted = completedCount === todos.length

  return (
    <div
      data-task-group-status={allCompleted ? "completed" : "running"}
      className="flex w-full min-w-0 flex-col gap-1 self-start"
    >
      <div className="flex h-7 items-center justify-between p-0 text-xs text-muted-foreground/60">
        <span className="flex items-center gap-1.5 text-[13px] font-medium text-muted-foreground/90">
          <ListTodo className="size-3.5 text-muted-foreground/60" />
          {t(todos.length === 1 ? "{{tasks}} task" : "{{tasks}} tasks", {
            tasks: todos.length,
          })}
        </span>
        <span className="tabular-nums text-[12px] text-muted-foreground/60">
          {t("{{completed}} completed", {
            completed: completedCount,
          })}
        </span>
      </div>

      <div className="flex flex-col gap-0.5">
        {todos.map((todo, i) => {
          const rowKey = `${todo.content}-${i}`
          const open = manualOpen[rowKey] ?? false
          const statusLabel =
            todo.status === "in_progress"
              ? t("In progress")
              : todo.status === "completed"
                ? t("Completed")
                : t("Pending")
          const extra = todo as AgentTodoItem & Record<string, unknown>
          const activeForm =
            typeof extra.activeForm === "string" && extra.activeForm.trim()
              ? extra.activeForm.trim()
              : null
          const description =
            typeof extra.description === "string" && extra.description.trim()
              ? extra.description.trim()
              : null
          const notes =
            typeof extra.notes === "string" && extra.notes.trim()
              ? extra.notes.trim()
              : null

          return (
            <div key={rowKey} className="w-full self-stretch">
              <Button
                type="button"
                variant="ghost"
                aria-expanded={open}
                onClick={() =>
                  setManualOpen((current) => ({ ...current, [rowKey]: !open }))
                }
                className="flex h-7 w-full cursor-pointer items-center justify-start gap-2 rounded-md p-0 text-left font-normal hover:bg-transparent hover:text-inherit active:bg-transparent aria-expanded:bg-transparent aria-expanded:text-inherit focus-visible:ring-2 focus-visible:ring-ring/25"
              >
                <span
                  className="flex size-3.5 shrink-0 items-center justify-center text-muted-foreground/60"
                  data-task-status={todo.status}
                  aria-hidden="true"
                >
                  {todo.status === "completed" ? (
                    <Check className="size-3.5 text-muted-foreground/70" strokeWidth={2.2} />
                  ) : todo.status === "in_progress" ? (
                    <LoaderCircle className="size-3.5 motion-safe:animate-spin text-muted-foreground/60" strokeWidth={2} />
                  ) : (
                    <span className="text-[11px] font-mono text-muted-foreground/50">{i + 1}</span>
                  )}
                </span>
                <span className="truncate text-[13px] font-medium text-muted-foreground/90">
                  {todo.content}
                </span>
                <span className="text-muted-foreground/30 select-none" aria-hidden="true">
                  |
                </span>
                <span className="min-w-0 flex-1 truncate text-[12px] text-muted-foreground/60 tabular-nums">
                  {statusLabel}
                </span>
                <ChevronsUpDown
                  className="size-3.5 shrink-0 text-muted-foreground/50 ml-auto"
                  aria-hidden="true"
                />
              </Button>

              <div
                className="grid transition-[grid-template-rows,opacity] duration-200 motion-reduce:transition-none"
                style={{
                  gridTemplateRows: open ? "1fr" : "0fr",
                  opacity: open ? 1 : 0,
                }}
              >
                <div className="overflow-hidden">
                  {open && (
                    <div className="ml-[6.5px] border-l border-muted-foreground/30 hover:border-muted-foreground/70 transition-colors duration-150 pl-3.5 my-1.5 min-w-0">
                      <dl className="m-0 flex flex-col gap-1.5 rounded-md border border-border/40 bg-muted/50 p-2.5 text-xs leading-5 text-foreground/85">
                        <div className="flex min-w-0 flex-col gap-0.5">
                          <dt className="text-[11px] font-medium text-muted-foreground">
                            {t("Task")}
                          </dt>
                          <dd className="m-0 break-words whitespace-pre-wrap">
                            {todo.content}
                          </dd>
                        </div>
                        <div className="flex min-w-0 items-center gap-2">
                          <dt className="text-[11px] font-medium text-muted-foreground">
                            {t("Status")}
                          </dt>
                          <dd className="m-0 break-words">{statusLabel}</dd>
                        </div>
                        {activeForm && activeForm !== todo.content && (
                          <div className="flex min-w-0 flex-col gap-0.5">
                            <dt className="text-[11px] font-medium text-muted-foreground">
                              {t("Current step")}
                            </dt>
                            <dd className="m-0 break-words whitespace-pre-wrap">
                              {activeForm}
                            </dd>
                          </div>
                        )}
                        {description && (
                          <div className="flex min-w-0 flex-col gap-0.5">
                            <dt className="text-[11px] font-medium text-muted-foreground">
                              {t("Description")}
                            </dt>
                            <dd className="m-0 break-words whitespace-pre-wrap">
                              {description}
                            </dd>
                          </div>
                        )}
                        {notes && (
                          <div className="flex min-w-0 flex-col gap-0.5">
                            <dt className="text-[11px] font-medium text-muted-foreground">
                              {t("Notes")}
                            </dt>
                            <dd className="m-0 break-words whitespace-pre-wrap">
                              {notes}
                            </dd>
                          </div>
                        )}
                      </dl>
                    </div>
                  )}
                </div>
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}
