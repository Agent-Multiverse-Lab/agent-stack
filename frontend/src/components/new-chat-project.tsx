import { useContext, useRef, useState } from "react"
import { Popover } from "@base-ui/react/popover"
import { Check, ChevronDown, Folder, FolderPlus, FolderX, History, Search } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { ProjectContext } from "@/context/projects"
import { useTranslation } from "@/i18n"

const row = "h-7 w-full justify-start gap-1.5 rounded-md px-1.5 text-[13px] font-normal [&_svg]:size-3.5"

export function NewChatProject({ projectId, disabled }: { projectId?: string; disabled: boolean }) {
  const { t } = useTranslation()
  const context = useContext(ProjectContext)
  const search = useRef<HTMLInputElement>(null)
  const firstMatch = useRef<HTMLButtonElement>(null)
  const [query, setQuery] = useState("")
  if (!context) return null
  const { projects, open, choose, loading, error, refresh } = context
  const current = projects.find((item) => item.project_id === projectId)
  const label = current?.name ?? (projectId ? t(loading ? "Loading…" : "Project unavailable") : t("Select project"))
  const keyword = query.trim().toLocaleLowerCase()
  const matches = keyword ? projects.filter((item) => item.name.toLocaleLowerCase().includes(keyword)) : projects

  return (
    <div className="min-w-0 max-w-1/2">
      <Popover.Root onOpenChange={(visible) => { if (!visible) setQuery("") }}>
        <Popover.Trigger disabled={disabled} title={current?.workdir_path ? t("Personal workspace · /{{path}}", { path: current.workdir_path }) : label} render={<Button variant="ghost" size="sm" className="h-7 min-w-0 max-w-full gap-1.5 rounded-md text-[13px] text-muted-foreground" />}>
          <Folder /><span className="truncate">{label}</span><ChevronDown />
        </Popover.Trigger>
        <Popover.Portal>
          <Popover.Positioner side="top" align="start" sideOffset={4} className="z-50">
            <Popover.Popup initialFocus={search} aria-label={t("Select project")} className="flex max-h-(--available-height) w-[min(300px,85vw)] flex-col overflow-hidden rounded-lg border bg-popover text-popover-foreground shadow-md outline-none">
              <div className="mx-3 mt-1.5 flex shrink-0 items-center gap-1.5">
                <Search className="size-3.5 shrink-0 text-muted-foreground" />
                <Input
                  ref={search}
                  type="search"
                  aria-label={t("Search projects")}
                  placeholder={t("Search projects")}
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.nativeEvent.isComposing || !firstMatch.current) return
                    if (event.key === "ArrowDown") firstMatch.current.focus()
                    else if (event.key === "Enter" && keyword) firstMatch.current.click()
                    else return
                    event.preventDefault()
                  }}
                  className="h-7 border-0 bg-transparent p-0 text-[13px] focus-visible:ring-0"
                />
              </div>
              <div className="max-h-[260px] min-h-0 overflow-y-auto px-1.5 py-1">
                <Popover.Close aria-pressed={!projectId} onClick={() => choose(null)} render={<Button variant="ghost" className={row} />}>
                  <FolderX />{t("No project")}{!projectId && <Check className="ml-auto text-primary" />}
                </Popover.Close>
                {matches.map((item, index) => (
                  <Popover.Close
                    key={item.project_id}
                    ref={index === 0 ? firstMatch : undefined}
                    aria-pressed={item === current}
                    onClick={() => choose(item.project_id)}
                    title={item.workdir_path ? t("Personal workspace · /{{path}}", { path: item.workdir_path }) : item.name}
                    render={<Button variant="ghost" className={row} />}
                  >
                    <Folder /><span className="truncate">{item.name}</span>{item === current && <Check className="ml-auto text-primary" />}
                  </Popover.Close>
                ))}
                {error ? (
                  <Button variant="ghost" className={row} onClick={refresh}>{t("Retry")}</Button>
                ) : !matches.length && (
                  <p role="status" className="py-6 text-center text-xs text-muted-foreground">
                    {loading ? t("Loading…") : keyword ? t("No matching projects") : t("No projects yet")}
                  </p>
                )}
              </div>
              <div className="shrink-0 border-t p-1.5">
                <Popover.Close onClick={() => open("folder")} render={<Button variant="ghost" className={row} />}>
                  <FolderPlus />{t("New project")}
                </Popover.Close>
                <Popover.Close onClick={() => open("history")} render={<Button variant="ghost" className={row} />}>
                  <History />{t("Add from chat history")}
                </Popover.Close>
              </div>
            </Popover.Popup>
          </Popover.Positioner>
        </Popover.Portal>
      </Popover.Root>
    </div>
  )
}
