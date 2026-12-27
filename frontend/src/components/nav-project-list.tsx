import { useNavigate, useSearchParams } from "react-router"
import { useProjects } from "@/context/projects"
import { useEffect, useId, useState } from "react"
import {
  ChevronDownIcon,
  FolderOpenIcon,
  FolderIcon,
  HistoryIcon,
  MoreHorizontalIcon,
  PencilIcon,
  PinIcon,
  PinOffIcon,
  PlusIcon,
  SquarePenIcon,
  Trash2Icon,
} from "lucide-react"

import { deleteProject, updateProject, type ProjectResponse } from "@/api/project"
import { NavProjects } from "@/components/nav-projects"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { SidebarGroup, SidebarGroupLabel, SidebarMenu, SidebarMenuAction, SidebarMenuButton, SidebarMenuItem } from "@/components/ui/sidebar"
import { useTranslation } from "@/i18n"

type ProjectActionMenuProps =
  | {
      project?: undefined
      onCreate: () => void
      onHistory: () => void
    }
  | {
      project: ProjectResponse
      saving: boolean
      onRename: () => void
      onTogglePin: () => void
      onDelete: () => void
    }

export function ProjectActionMenu(props: ProjectActionMenuProps) {
  const { t } = useTranslation()

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <SidebarMenuAction
            showOnHover
            className="top-0 right-0 size-7 focus-visible:ring-2 focus-visible:ring-ring/50 aria-expanded:bg-sidebar-accent aria-expanded:text-sidebar-accent-foreground pointer-coarse:opacity-100 peer-data-[size=default]/menu-button:top-px pointer-coarse:peer-data-[size=default]/menu-button:top-0 pointer-coarse:peer-data-[size=default]/menu-button:size-10"
          />
        }
        aria-label={
          props.project
            ? t("Project actions: {{name}}", { name: props.project.name })
            : t("Project actions")
        }
      >
        <MoreHorizontalIcon />
      </DropdownMenuTrigger>
      <DropdownMenuContent className="w-fit" side="right" align="start">
        {!props.project ? (
          <>
            <DropdownMenuItem onClick={props.onCreate}>
              <PlusIcon /><span>{t("New project")}</span>
            </DropdownMenuItem>
            <DropdownMenuItem onClick={props.onHistory}>
              <HistoryIcon /><span>{t("Add from chat history")}</span>
            </DropdownMenuItem>
          </>
        ) : (
          <>
            <DropdownMenuItem onClick={props.onRename}>
              <PencilIcon />
              <span>{t("Rename")}</span>
            </DropdownMenuItem>
            <DropdownMenuItem disabled={props.saving} onClick={props.onTogglePin}>
              {props.project.pinned ? <PinOffIcon /> : <PinIcon />}
              <span>{t(props.project.pinned ? "Unpin" : "Pin")}</span>
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" onClick={props.onDelete}>
              <Trash2Icon />
              <span>{t("Delete project")}</span>
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export function NavProjectList() {
  const { projects, revision, refresh, expanded: opened, expand, choose, open: create, loading, error } = useProjects()
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(true)
  const listId = useId()
  const navigate = useNavigate()
  const [search] = useSearchParams()
  const [dialog, setDialog] = useState<{ action: "rename" | "delete"; project: ProjectResponse } | null>(null)
  const [name, setName] = useState("")
  const [saving, setSaving] = useState(false)
  const [actionError, setActionError] = useState("")

  function open(action: "rename" | "delete", project: ProjectResponse) {
    setName(project.name)
    setActionError("")
    setDialog({ action, project })
  }

  async function submit() {
    if (!dialog || saving) return
    setSaving(true)
    setActionError("")
    try {
      if (dialog.action === "rename") await updateProject(dialog.project.project_id, { name: name.trim() })
      else {
        await deleteProject(dialog.project.project_id)
        if (search.get("project") === dialog.project.project_id) navigate("/", { replace: true })
        expand(dialog.project.project_id, false)
      }
      setDialog(null)
      refresh()
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : t("Operation failed. Please try again."))
    } finally {
      setSaving(false)
    }
  }

  async function pin(project: ProjectResponse) {
    setSaving(true)
    setActionError("")
    try {
      await updateProject(project.project_id, { pinned: !project.pinned })
      refresh()
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : t("Operation failed. Please try again."))
    } finally {
      setSaving(false)
    }
  }

  useEffect(() => {
    if (opened.size) setExpanded(true)
  }, [opened])

  const hasList = loading || Boolean(error) || (!dialog && Boolean(actionError)) || projects.length > 0

  return <>
    <SidebarGroup className="min-h-0 shrink-0 py-0 group-data-[collapsible=icon]:hidden" aria-label={t("Projects")}>
      <SidebarGroupLabel className="group/menu-item relative h-7 px-0">
        <Button
          type="button"
          variant="ghost"
          aria-expanded={expanded}
          aria-controls={hasList ? listId : undefined}
          onClick={() => setExpanded((value) => !value)}
          className="h-full w-full justify-start gap-1 rounded-sm px-2 pr-8 text-left text-sm font-semibold text-muted-foreground hover:bg-transparent hover:text-foreground aria-expanded:bg-transparent aria-expanded:text-muted-foreground"
        >
          <ChevronDownIcon className={`order-last size-3.5 shrink-0 opacity-0 transition-[opacity,transform] group-hover/button:opacity-100 group-focus-visible/button:opacity-100 pointer-coarse:opacity-100 motion-reduce:transition-none ${expanded ? "" : "-rotate-90"}`} />
          <span>{t("Projects")}</span>
        </Button>
        <ProjectActionMenu onCreate={() => create("folder")} onHistory={() => create("history")} />
      </SidebarGroupLabel>
      {hasList && (
        <SidebarMenu id={listId} style={expanded ? undefined : { display: "none" }} className="min-h-0 flex-1 gap-0.5">
          {loading && <SidebarMenuItem><p role="status" className="px-2 py-1 text-xs text-muted-foreground">{t("Loading…")}</p></SidebarMenuItem>}
          {error && <SidebarMenuItem><p role="alert" className="px-2 py-1 text-xs text-destructive">{error}</p><Button variant="ghost" size="sm" onClick={refresh}>{t("Retry")}</Button></SidebarMenuItem>}
          {!dialog && actionError && <SidebarMenuItem><p role="alert" className="px-2 py-1 text-xs text-destructive">{actionError}</p></SidebarMenuItem>}
          {projects.map((project) => <SidebarMenuItem key={project.project_id}>
            <SidebarMenuButton
              id={`project-${project.project_id}`}
              aria-expanded={opened.has(project.project_id)}
              aria-controls={`project-threads-${project.project_id}`}
              onClick={() => expand(project.project_id, !opened.has(project.project_id))}
              title={project.workdir_path ? `${project.name}\n${project.workdir_path}` : project.name}
              className="h-[30px] gap-[7px] px-[7px] text-[13px] font-normal group-has-data-[sidebar=menu-action]/menu-item:pr-14 pointer-coarse:h-10 pointer-coarse:group-has-data-[sidebar=menu-action]/menu-item:pr-20 [&_svg]:size-[17px]"
            >
              {opened.has(project.project_id) ? <FolderOpenIcon /> : <FolderIcon />}
              <span>{project.name}</span>
            </SidebarMenuButton>
            <SidebarMenuAction
              showOnHover
              aria-label={t("Start chat in {{name}}", { name: project.name })}
              title={t("Start chat in {{name}}", { name: project.name })}
              disabled={saving}
              onClick={() => choose(project.project_id)}
              className="right-7 size-7 focus-visible:ring-2 focus-visible:ring-ring/50 peer-data-[size=default]/menu-button:top-px pointer-coarse:right-10 pointer-coarse:size-10 pointer-coarse:opacity-100 pointer-coarse:peer-data-[size=default]/menu-button:top-0"
            >
              <SquarePenIcon />
            </SidebarMenuAction>
            <ProjectActionMenu
              project={project}
              saving={saving}
              onRename={() => open("rename", project)}
              onTogglePin={() => void pin(project)}
              onDelete={() => open("delete", project)}
            />
            {opened.has(project.project_id) && <div id={`project-threads-${project.project_id}`}>
              <NavProjects projectId={project.project_id} revision={revision} onChanged={refresh} />
            </div>}
          </SidebarMenuItem>)}
        </SidebarMenu>
      )}
    </SidebarGroup>
    <Dialog open={dialog !== null} onOpenChange={(isOpen) => { if (!isOpen && !saving) setDialog(null) }}>
      <DialogContent showCloseButton={!saving}>
        <DialogHeader>
          <DialogTitle>{t(dialog?.action === "delete" ? "Delete project" : "Rename project")}</DialogTitle>
          <DialogDescription className={dialog?.action === "delete" ? "" : "sr-only"}>
            {dialog?.action === "delete" ? t("Delete {{name}}? Its chats will be archived. All files will be kept.", { name: dialog.project.name }) : t("Project name")}
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={(event) => { event.preventDefault(); void submit() }}>
          {dialog?.action !== "delete" && <Input autoFocus placeholder={t("Project name")} maxLength={255} aria-label={t("Project name")} value={name} disabled={saving} onChange={(event) => setName(event.target.value)} />}
          {actionError && <p role="alert" className="mt-2 text-sm text-destructive">{actionError}</p>}
          <DialogFooter className="mt-4">
            <Button type="button" variant="ghost" disabled={saving} onClick={() => setDialog(null)}>{t("Cancel")}</Button>
            <Button type="submit" variant={dialog?.action === "delete" ? "destructive" : "default"} disabled={saving || (dialog?.action !== "delete" && !name.trim())}>
              {t(saving ? "Processing..." : dialog?.action === "delete" ? "Delete" : "Save")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  </>
}
