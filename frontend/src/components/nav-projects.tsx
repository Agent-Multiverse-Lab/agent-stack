"use client"

import { useEffect, useEffectEvent, useId, useRef, useState, type ReactNode } from "react"
import {
  ArrowRightIcon,
  ChevronDownIcon,
  FolderIcon,
  MoreHorizontalIcon,
  PinIcon,
  PinOffIcon,
  Trash2Icon,
} from "lucide-react"
import { Link, useMatch, useNavigate } from "react-router"

import { deleteThread, listThreads, renameThread, updateThread } from "@/api/thread"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import {
  SidebarGroup,
  SidebarGroupLabel,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar"
import { useTranslation } from "@/i18n"
import type { ThreadMetadataResponse } from "@/api/thread"

export interface NavProjectsProps {
  onSearch?: () => void
  query?: string
  projectId?: string
  pinnedOnly?: boolean
  revision?: number
  onChanged?: () => void
  leading?: ReactNode
  hasLeading?: boolean
}

export function NavProjects({ onSearch, query = "", projectId, pinnedOnly = false, revision = 0, onChanged, leading, hasLeading = false }: NavProjectsProps) {
  const { t } = useTranslation()
  const threadId = useMatch("/c/:threadId")?.params.threadId
  const navigate = useNavigate()
  const [threads, setThreads] = useState<ThreadMetadataResponse[]>([])
  const [expanded, setExpanded] = useState(true)
  const listId = useId()
  const [cursor, setCursor] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState("")
  const [selected, setSelected] = useState<ThreadMetadataResponse | null>(null)
  const [action, setAction] = useState<"rename" | "delete">("rename")
  const [title, setTitle] = useState("")
  const [saving, setSaving] = useState(false)
  const [actionError, setActionError] = useState("")
  const version = useRef(0)
  const lastLoadMore = useRef(false)

  const normalizedQuery = query.trim().toLocaleLowerCase()
  const visibleThreads = normalizedQuery
    ? threads.filter((thread) =>
        thread.title.toLocaleLowerCase().includes(normalizedQuery),
      )
    : threads

  async function load(more = false) {
    const next = more ? cursor : undefined
    if (more && !next) return
    const current = ++version.current
    lastLoadMore.current = more
    if (more) setLoadingMore(true)
    else setLoading(true)
    setError("")
    try {
      const result = await listThreads({
        limit: 50,
        cursor: next ?? undefined,
        project_id: projectId,
        unassigned: projectId === undefined && !pinnedOnly,
        pinned: pinnedOnly ? true : undefined,
      })
      if (current !== version.current) return
      setThreads((previous) =>
        more
          ? [
              ...previous,
              ...result.items.filter(
                (item) =>
                  !previous.some(
                    (existing) => existing.thread_id === item.thread_id,
                  ),
              ),
            ]
          : result.items,
      )
      setCursor(result.has_more === false ? null : (result.next_cursor ?? null))
    } catch (cause) {
      if (current === version.current) {
        setError(
          cause instanceof Error
            ? cause.message
            : t("Session loading failed"),
        )
      }
    } finally {
      if (current === version.current) {
        setLoading(false)
        setLoadingMore(false)
      }
    }
  }

  const onThreadChange = useEffectEvent(() => void load())
  useEffect(() => {
    const refresh = () => onThreadChange()
    window.addEventListener("thread-title-updated", refresh)
    return () => window.removeEventListener("thread-title-updated", refresh)
  }, [])
  useEffect(() => {
    onThreadChange()
    const requestVersion = version
    return () => {
      requestVersion.current++
    }
  }, [revision, projectId, pinnedOnly])

  async function organize(item: ThreadMetadataResponse, fields: { pinned: boolean }) {
    if (saving) return
    setSaving(true)
    setError("")
    try {
      await updateThread(item.thread_id, fields)
      onChanged?.()
      if (!onChanged) void load()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Operation failed. Please try again."))
    } finally {
      setSaving(false)
    }
  }

  function openAction(
    thread: ThreadMetadataResponse,
    nextAction: "rename" | "delete",
  ) {
    setSelected(thread)
    setAction(nextAction)
    setTitle(thread.title)
    setActionError("")
  }

  async function submit() {
    if (!selected || saving || (action !== "delete" && !title.trim())) return
    setSaving(true)
    setActionError("")
    try {
      if (action === "rename") {
        const updated = await renameThread(selected.thread_id, title.trim())
        setThreads((previous) =>
          previous.map((item) =>
            item.thread_id === selected.thread_id ? updated : item,
          ),
        )
      } else {
        await deleteThread(selected.thread_id)
        setThreads((previous) =>
          previous.filter((item) => item.thread_id !== selected.thread_id),
        )
        if (threadId === selected.thread_id) navigate("/")
      }
      setSelected(null)
      onChanged?.()
    } catch (cause) {
      setActionError(
        cause instanceof Error
          ? cause.message
          : t("Operation failed. Please try again."),
      )
    } finally {
      setSaving(false)
    }
  }

  if (pinnedOnly && !threads.length && !hasLeading && !error) return null

  return (
    <>
      <SidebarGroup
        className="min-h-0 shrink-0 pt-1 group-data-[collapsible=icon]:hidden"
        aria-label={t(pinnedOnly ? "Pinned" : projectId === undefined ? "Session history" : "Project sessions")}
      >
        {projectId === undefined && <SidebarGroupLabel className="h-7 px-0">
          <Button
            type="button"
            variant="ghost"
            aria-expanded={expanded}
            aria-controls={listId}
            onClick={() => setExpanded((value) => !value)}
            className="h-full w-full justify-start gap-1 rounded-sm px-2 text-left text-sm font-semibold text-muted-foreground hover:bg-transparent hover:text-foreground aria-expanded:bg-transparent aria-expanded:text-muted-foreground"
          >
            <ChevronDownIcon className={`order-last size-3.5 shrink-0 opacity-0 transition-[opacity,transform] group-hover/button:opacity-100 group-focus-visible/button:opacity-100 pointer-coarse:opacity-100 motion-reduce:transition-none ${expanded ? "" : "-rotate-90"}`} />
            <span>{t(pinnedOnly ? "Pinned" : "Sessions")}</span>
          </Button>
        </SidebarGroupLabel>}
        <SidebarMenu id={listId} style={expanded ? undefined : { display: "none" }} className="min-h-0 flex-1 gap-0.5">
          {leading}
          {visibleThreads.map((item) => (
            <SidebarMenuItem key={item.thread_id}>
              <SidebarMenuButton
                render={
                  <Link
                    to={`/c/${encodeURIComponent(item.thread_id)}`}
                    state={{ projectId: item.project_id }}
                  />
                }
                className={
                  pinnedOnly
                    ? "px-2 pr-14 group-has-data-[sidebar=menu-action]/menu-item:pr-14 text-[13px]"
                    : "px-2 text-[13px]"
                }
                isActive={threadId === item.thread_id}
                title={item.title}
                aria-current={
                  threadId === item.thread_id ? "page" : undefined
                }
              >
                <span className="min-w-0 flex-1 truncate">{item.title}</span>
              </SidebarMenuButton>
              {pinnedOnly && <SidebarMenuAction className="right-7" disabled={saving} aria-label={t("Unpin {{name}}", { name: item.title })} onClick={() => void organize(item, { pinned: false })}><PinOffIcon /></SidebarMenuAction>}
              <DropdownMenu>
                <DropdownMenuTrigger
                  render={
                    <SidebarMenuAction
                      showOnHover
                      className="aria-expanded:bg-sidebar-accent aria-expanded:text-sidebar-accent-foreground"
                    />
                  }
                  aria-label={t("Session actions: {{title}}", {
                    title: item.title,
                  })}
                >
                  <MoreHorizontalIcon />
                  {/* <span className="sr-only">{t("More")}</span> */}
                </DropdownMenuTrigger>
                <DropdownMenuContent
                  className="w-fit"
                  side="right"
                  align="start"
                >
                  <DropdownMenuItem
                    onClick={() => navigate(`/c/${encodeURIComponent(item.thread_id)}`, { state: { projectId: item.project_id } })}
                  >
                    <FolderIcon />
                    <span>{t("Open session")}</span>
                  </DropdownMenuItem>
                  <DropdownMenuItem onClick={() => openAction(item, "rename")}>
                    <ArrowRightIcon />
                    <span>{t("Rename")}</span>
                  </DropdownMenuItem>
                  <DropdownMenuItem disabled={saving} onClick={() => void organize(item, { pinned: !item.pinned })}>
                    {item.pinned ? <PinOffIcon /> : <PinIcon />}
                    <span>{t(item.pinned ? "Unpin" : "Pin")}</span>
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    variant="destructive"
                    onClick={() => openAction(item, "delete")}
                  >
                    <Trash2Icon />
                    <span>{t("Delete session")}</span>
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </SidebarMenuItem>
          ))}
          {error && (
            <SidebarMenuItem>
              <p role="alert" className="px-2 py-1 text-xs text-destructive">
                {error}
              </p>
              <Button
                variant="ghost"
                size="sm"
                type="button"
                onClick={() => void load(lastLoadMore.current)}
              >
                {t("Retry")}
              </Button>
            </SidebarMenuItem>
          )}
          {!error && ((loading && !threads.length) || loadingMore) && (
            <SidebarMenuItem>
              <p role="status" className="px-2 py-1 text-xs text-muted-foreground">
                {t("Loading…")}
              </p>
            </SidebarMenuItem>
          )}
          {!error && !loading && !threads.length && !pinnedOnly && (
            <SidebarMenuItem>
              <p className="px-2 py-1 text-xs text-muted-foreground">
                {t("No sessions")}
              </p>
            </SidebarMenuItem>
          )}
          {!error &&
            !loading &&
            Boolean(normalizedQuery) &&
            threads.length > 0 &&
            !visibleThreads.length && (
              <SidebarMenuItem>
                <p className="px-2 py-1 text-xs text-muted-foreground">
                  {t("No matching session titles found.")}
                </p>
              </SidebarMenuItem>
            )}
          {cursor && !loadingMore && !error && (
            <SidebarMenuItem>
              <SidebarMenuButton disabled={loading} onClick={() => void load(true)}>
                <MoreHorizontalIcon />
                <span>{t("Load more")}</span>
              </SidebarMenuButton>
            </SidebarMenuItem>
          )}
          {onSearch && <SidebarMenuItem>
            <SidebarMenuButton
              className="text-sidebar-foreground/70"
              onClick={onSearch}
            >
              <span>{t("Search sessions")}</span>
            </SidebarMenuButton>
          </SidebarMenuItem>}
        </SidebarMenu>
      </SidebarGroup>

      <Dialog
        open={selected !== null}
        onOpenChange={(open) => {
          if (!open && !saving) setSelected(null)
        }}
      >
        <DialogContent showCloseButton={!saving}>
          <DialogHeader>
            <DialogTitle>
              {action === "rename"
                ? t("Rename session")
                : t("Delete session")}
            </DialogTitle>
            <DialogDescription
              className={action !== "delete" ? "sr-only" : "break-words"}
            >
              {action === "rename"
                ? t("Enter a new session title")
                : t(
                  "Delete {{title}}? This session will be removed from your history.",
                  { title: selected?.title },
                )}
            </DialogDescription>
          </DialogHeader>
          <form
            onSubmit={(event) => {
              event.preventDefault()
              void submit()
            }}
          >
            {action !== "delete" && (
              <Input
                autoFocus
                maxLength={255}
                value={title}
                aria-label={t("Session title")}
                disabled={saving}
                onChange={(event) => setTitle(event.target.value)}
              />
            )}
            {actionError && (
              <p role="alert" className="mt-2 text-sm text-destructive">
                {actionError}
              </p>
            )}
            <DialogFooter className="mt-4">
              <Button
                variant="ghost"
                type="button"
                disabled={saving}
                onClick={() => setSelected(null)}
              >
                {t("Cancel")}
              </Button>
              <Button
                variant={action === "delete" ? "destructive" : "default"}
                type="submit"
                disabled={saving || (action !== "delete" && !title.trim())}
              >
                {saving
                  ? t("Processing...")
                  : action !== "delete"
                    ? t("Save")
                    : t("Delete")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  )
}
