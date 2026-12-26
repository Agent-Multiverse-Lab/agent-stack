import { useEffect, useEffectEvent, useRef, useState, type ReactNode } from "react"
import { ChevronRight, Folder, FolderOpen, SquarePen } from "lucide-react"

import { WORKSPACE_ROOT } from "@/api/sandbox"
import { NewFolder } from "@/components/common/new-folder"
import { childPath, listProjectFolders, workspacePath, type FolderListing } from "@/components/project-folders"
import { Button } from "@/components/ui/button"
import { DialogDescription, DialogFooter } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"

function hasHiddenFolder(path: string) {
  return path.split("/").some((part) => part.startsWith("."))
}

export function ProjectDirectory({ path, onChange, disabled, onCancel, onCreate, children }: {
  path: string
  onChange: (path: string) => void
  disabled: boolean
  onCancel: () => void
  onCreate: () => void
  children: ReactNode
}) {
  const { t } = useTranslation()
  const [showHidden, setShowHidden] = useState(() => hasHiddenFolder(path))
  const [draft, setDraft] = useState<string | null>(null)
  const [listing, setListing] = useState<FolderListing | null>(null)
  const [error, setError] = useState("")
  const [revision, setRevision] = useState(0)
  const pendingEnter = useRef(false)
  const highlighted = useRef<HTMLButtonElement>(null)
  const breadcrumbs = useRef<HTMLElement>(null)
  const editing = draft !== null
  const loading = !listing && !error
  const parts = path ? path.split("/") : []
  const currentName = parts.at(-1) ?? t("Home folder")

  function browse(next: string) {
    pendingEnter.current = false
    setDraft(null)
    if (hasHiddenFolder(next)) setShowHidden(true)
    onChange(next)
    if (next === path && !editing) setRevision((value) => value + 1)
  }

  function toggleHidden() {
    pendingEnter.current = false
    setShowHidden(!showHidden)
    if (showHidden && hasHiddenFolder(path)) onChange("")
  }

  const receive = useEffectEvent((result: FolderListing) => {
    // 快速输入后立即按回车也要等当前查询验证通过，不能确认上一次的结果。
    if (result.match !== undefined && (pendingEnter.current || (!editing && result.match !== path))) {
      browse(result.match)
      return
    }
    pendingEnter.current = false
    setListing(result)
  })

  useEffect(() => {
    const controller = new AbortController()
    setListing(null)
    setError("")
    const timer = window.setTimeout(() => {
      listProjectFolders(path, draft, showHidden, controller.signal)
        .then((result) => { if (!controller.signal.aborted) receive(result) })
        .catch((cause: unknown) => {
          if (controller.signal.aborted) return
          pendingEnter.current = false
          setError(cause instanceof Error ? cause.message : t("Request failed"))
        })
    }, draft === null ? 0 : 120)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [path, draft, showHidden, revision, t])

  useEffect(() => {
    highlighted.current?.scrollIntoView?.({ block: "nearest" })
    const nav = breadcrumbs.current
    if (nav) nav.scrollLeft = nav.scrollWidth
  }, [listing])

  return <>
    <div className="flex min-h-12 items-center gap-3 border-b pr-4 pb-3 pl-6">
      {editing ? (
        <Input
          autoFocus
          aria-label={t("Edit folder path")}
          placeholder={t("Enter a personal workspace path")}
          value={draft}
          onChange={(event) => { pendingEnter.current = false; setDraft(event.target.value) }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return
            if (event.key === "Escape") {
              event.preventDefault()
              event.stopPropagation()
              browse(path)
            } else if (event.key === "Enter") {
              event.preventDefault()
              if (loading) pendingEnter.current = true
              else if (listing?.match !== undefined) browse(listing.match)
            }
          }}
        />
      ) : (
        <>
          <nav ref={breadcrumbs} aria-label={t("Folder path")} className="flex min-w-0 flex-1 items-center gap-2 overflow-x-auto text-muted-foreground">
            {["", ...parts].map((name, index) => (
              <span key={index} className="flex shrink-0 items-center gap-2">
                {index > 0 && <ChevronRight className="size-3.5" />}
                <Button
                  variant="ghost"
                  className="px-0 text-inherit hover:bg-transparent"
                  disabled={disabled || loading}
                  aria-current={index === parts.length ? "location" : undefined}
                  onClick={() => browse(parts.slice(0, index).join("/"))}
                >
                  {name || t("Home folder")}
                </Button>
              </span>
            ))}
          </nav>
          <Button
            variant="ghost" size="icon" aria-label={t("Edit folder path")}
            disabled={disabled || loading} className="text-muted-foreground"
            onClick={() => setDraft(path ? `/${path}/` : "/")}
          >
            <SquarePen />
          </Button>
        </>
      )}
    </div>

    <div className="flex h-[clamp(300px,48dvh,480px)] min-h-36 gap-4 p-4" aria-busy={loading}>
      {loading && <Spinner className="m-auto" aria-label={t("Loading…")} />}
      {error && (
        <div className="m-auto flex flex-wrap items-center justify-center gap-3">
          <p role="alert" className="break-all text-destructive">{error}</p>
          <Button variant="link" className="px-0" onClick={() => browse("")}>{t("Back to home folder")}</Button>
        </div>
      )}
      {listing?.columns.map((column) => (
        <div key={column.path} className="min-w-0 flex-1 overflow-y-auto not-first:border-l not-first:pl-4">
          {!column.names.length && <p className="px-2 py-4 text-[13px] text-muted-foreground">{t("This folder is empty")}</p>}
          {column.names.map((name) => {
            const target = childPath(column.path, name)
            const selected = target === listing.match
            return (
              <Button
                key={name} ref={selected ? highlighted : undefined}
                variant="ghost" aria-pressed={selected} disabled={disabled}
                className="flex h-[38px] w-full justify-start gap-2 rounded-md px-2 text-left focus-visible:ring-inset aria-pressed:bg-sidebar-primary"
                onClick={() => browse(target)}
              >
                {selected ? <FolderOpen className="size-[18px] text-primary" /> : <Folder className="size-[18px] text-muted-foreground" />}
                <span className="min-w-0 flex-1 truncate" title={name}>{name}</span>
                <ChevronRight className="size-[15px] text-muted-foreground" />
              </Button>
            )
          })}
        </div>
      ))}
    </div>

    <DialogFooter className="flex-wrap items-center justify-between gap-x-3 gap-y-2 border-t px-6 py-4">
      <div className="basis-full space-y-1 text-xs text-muted-foreground">
        <DialogDescription className="text-xs">
          {t("The selected folder becomes the project workspace. Files are saved directly inside it without creating another folder.")}
        </DialogDescription>
        {children}
      </div>
      <div className="flex items-center gap-3">
        <NewFolder
          parent={workspacePath(path)} parentName={currentName}
          disabled={disabled || editing || !listing}
          onCreated={(absolute) => browse(absolute.slice(WORKSPACE_ROOT.length + 1))}
        />
        <Button variant="ghost" className="px-0 text-muted-foreground hover:bg-transparent"
          aria-pressed={showHidden} disabled={disabled} onClick={toggleHidden}>
          {t(showHidden ? "Hide hidden folders" : "Show hidden folders")}
        </Button>
      </div>
      <div className="ml-auto flex items-center gap-3">
        <Button variant="outline" disabled={disabled} onClick={onCancel}>{t("Cancel")}</Button>
        <Button
          disabled={disabled || editing || !path || !currentName.trim() || listing?.match !== path}
          className="enabled:bg-foreground enabled:text-background enabled:hover:bg-foreground/90 enabled:active:bg-foreground/80"
          onClick={onCreate}
        >
          {t(disabled ? "Processing..." : "Create and select")}
        </Button>
      </div>
    </DialogFooter>
  </>
}
