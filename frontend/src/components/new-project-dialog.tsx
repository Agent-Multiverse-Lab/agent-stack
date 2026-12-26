import { useEffect, useRef, useState } from "react"
import { Folder } from "lucide-react"

import { createProject, listProjectHistory, type ProjectHistoryItem } from "@/api/project"
import { ProjectDirectory } from "@/components/project-directory"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { useProjects, type ProjectSource } from "@/context/projects"
import { useTranslation } from "@/i18n"

function HistoryFolders({ onSelect }: { onSelect: (item: ProjectHistoryItem) => void }) {
  const { t } = useTranslation()
  const [query, setQuery] = useState("")
  const [offset, setOffset] = useState(0)
  const [result, setResult] = useState<Awaited<ReturnType<typeof listProjectHistory>> | null>(null)
  const [error, setError] = useState("")
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    let active = true
    const timer = window.setTimeout(() => {
      listProjectHistory(query, offset).then((page) => {
        if (active) setResult(page)
      }).catch((cause: unknown) => {
        if (active) setError(cause instanceof Error ? cause.message : t("Request failed"))
      })
    }, query ? 200 : 0)
    return () => { active = false; window.clearTimeout(timer) }
  }, [query, offset, retry, t])

  function search(value: string, start: number) {
    setError("")
    setResult(null)
    setQuery(value)
    setOffset(start)
    if (query === value && start === offset) setRetry((previous) => previous + 1)
  }

  return <>
    <Input autoFocus aria-label={t("Search sessions")} placeholder={t("Search sessions")} maxLength={255}
      value={query} onChange={(event) => search(event.target.value, 0)} />
    <div className="max-h-[45vh] min-h-24 min-w-0 space-y-1 overflow-y-auto text-sm text-muted-foreground">
      {error ? <p role="alert" className="text-destructive">{error}
        <Button variant="ghost" onClick={() => search(query, offset)}>{t("Retry")}</Button>
      </p> : !result ? <p role="status">{t("Loading…")}</p> : !result.items.length ?
        <p>{t("No chats with a separate folder found.")}</p> : result.items.map((item) => (
          <Button key={item.thread_id} variant="ghost" className="h-auto w-full justify-start px-2 py-2"
            title={item.workdir_path} onClick={() => onSelect(item)}>
            <Folder />
            <span className="min-w-0 text-left">
              <span className="block truncate text-foreground">{item.title}</span>
              <span className="block truncate text-xs">{item.workdir_path}</span>
            </span>
          </Button>
        ))}
    </div>
    {result && (offset > 0 || result.has_more) && <DialogFooter>
      <Button variant="ghost" disabled={!offset} onClick={() => search(query, Math.max(0, offset - 20))}>{t("Previous page")}</Button>
      <Button variant="ghost" disabled={!result.has_more} onClick={() => search(query, offset + result.items.length)}>{t("Next page")}</Button>
    </DialogFooter>}
  </>
}

export function NewProjectDialog({ source, onClose }: { source: ProjectSource; onClose: () => void }) {
  const { t } = useTranslation()
  const { projects, refresh, choose } = useProjects()
  const [selected, setSelected] = useState<ProjectHistoryItem | null>(null)
  const [path, setPath] = useState("")
  const [name, setName] = useState("")
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState("")
  const creation = useRef<{ intent: string; key: string } | null>(null)
  const picking = source === "history" && !selected

  async function save() {
    if (!path || !name.trim() || saving) return
    setSaving(true)
    setError("")
    try {
      const intent = JSON.stringify([name.trim(), path])
      if (creation.current?.intent !== intent) creation.current = { intent, key: crypto.randomUUID() }
      const created = await createProject(name.trim(), path, creation.current.key)
      onClose()
      refresh()
      choose(created.project_id)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Operation failed. Please try again."))
      setSaving(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !saving) onClose() }}>
      <DialogContent showCloseButton={!saving} className="max-h-[90dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t(picking ? "Add from chat history" : "New project")}</DialogTitle>
          <DialogDescription className={picking ? "" : "sr-only"}>
            {t(picking ? "Choose a chat to reuse its folder. The original chat stays where it is." : "Project name")}
          </DialogDescription>
        </DialogHeader>
        {picking ? <HistoryFolders onSelect={(item) => {
          setSelected(item)
          setPath(item.workdir_path)
          setName(item.title)
        }} /> : (
          <form className="min-w-0" onSubmit={(event) => { event.preventDefault(); void save() }}>
            <Input autoFocus placeholder={t("Project name")} maxLength={255} aria-label={t("Project name")}
              value={name} disabled={saving} onChange={(event) => setName(event.target.value)} />
            <ProjectDirectory path={path} onChange={setPath} disabled={saving} />
            {selected?.workdir_path === path && <p className="mt-2 text-sm text-muted-foreground">{t("The original chat and new project will share files.")}</p>}
            {projects.some((project) => project.workdir_path === path) && (
              <p role="status" className="mt-2 text-sm text-muted-foreground">{t("Another project uses this folder. Changes will appear in both projects.")}</p>
            )}
            {error && <p role="alert" className="mt-2 text-sm text-destructive">{error}</p>}
            <DialogFooter className="mt-4">
              <Button type="button" variant="ghost" disabled={saving} onClick={onClose}>{t("Cancel")}</Button>
              <Button type="submit" disabled={saving || !path || !name.trim()}>{t(saving ? "Processing..." : "Save")}</Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}
