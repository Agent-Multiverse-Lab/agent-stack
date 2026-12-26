import { useContext } from "react"
import { Check, ChevronDown, Folder, History, Plus } from "lucide-react"

import { Button } from "@/components/ui/button"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { ProjectContext } from "@/context/projects"
import { useTranslation } from "@/i18n"

export function NewChatProject({ projectId, disabled }: { projectId?: string; disabled: boolean }) {
  const { t } = useTranslation()
  const context = useContext(ProjectContext)
  if (!context) return null
  const { projects, open, choose, loading, error, refresh } = context
  const current = projects.find((item) => item.project_id === projectId)
  const label = current?.name ?? (projectId ? t(loading ? "Loading…" : "Project unavailable") : t("No project"))
  return (
    <div className="mx-3 -mb-0.5 flex min-h-9 items-start rounded-t-2xl bg-muted px-3.5 pt-1 pb-0.5">
      <DropdownMenu>
        <DropdownMenuTrigger disabled={disabled} render={<Button variant="ghost" size="sm" className="h-7 min-w-0 max-w-full gap-1.5 rounded-md text-[13px] text-muted-foreground" />}>
          <Folder /><span className="truncate">{label}</span><ChevronDown />
        </DropdownMenuTrigger>
        <DropdownMenuContent side="top" align="start" className="max-h-[60vh] w-[min(300px,85vw)] overflow-y-auto">
          <DropdownMenuItem onClick={() => choose(null)}>{t("No project")}{!projectId && <Check className="ml-auto" />}</DropdownMenuItem>
          {projects.map((item) => (
            <DropdownMenuItem key={item.project_id} onClick={() => choose(item.project_id)} title={item.workdir_path ?? undefined}>
              <Folder /><span className="truncate">{item.name}</span>{item === current && <Check className="ml-auto" />}
            </DropdownMenuItem>
          ))}
          {error && <DropdownMenuItem onClick={refresh}>{t("Retry")}</DropdownMenuItem>}
          <DropdownMenuSeparator />
          <DropdownMenuItem onClick={() => open("folder")}><Plus />{t("New project")}</DropdownMenuItem>
          <DropdownMenuItem onClick={() => open("history")}><History />{t("Add from chat history")}</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}
