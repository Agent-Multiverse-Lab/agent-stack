import { useEffect, useId, useState } from "react"
import { ArrowUp, Folder, LoaderCircle, Save } from "lucide-react"
import { toast } from "sonner"

import { ApiError } from "@/api/client"
import { listSandboxWorkspace, saveWorkspaceCopy, type WorkspaceCopySource } from "@/api/sandbox"
import { Button } from "@/components/ui/button"
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useTranslation } from "@/i18n"

interface CopyProps {
  threadId: string
  source: WorkspaceCopySource
  name: string
}

export function SaveWorkspaceCopy(props: CopyProps) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [saving, setSaving] = useState(false)

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!saving) setOpen(next) }}>
      <DialogTrigger
        render={<Button type="button" variant="ghost" size="icon-sm" />}
        title={t("Save a copy to workspace")}
        aria-label={t("Save a copy of {{name}}", { name: props.name })}
        className="shrink-0 text-muted-foreground"
      >
        <Save className="size-4" aria-hidden="true" />
      </DialogTrigger>
      {open && (
        <CopyDialog {...props} saving={saving} setSaving={setSaving} close={() => setOpen(false)} />
      )}
    </Dialog>
  )
}

function CopyDialog({
  threadId, source, name, saving, setSaving, close,
}: CopyProps & { saving: boolean; setSaving: (value: boolean) => void; close: () => void }) {
  const { t } = useTranslation()
  const nameId = useId()
  const [filename, setFilename] = useState(name)
  const [directory, setDirectory] = useState("/workspace")
  const [folders, setFolders] = useState<{ name: string; path: string }[] | null>(null)
  const [error, setError] = useState("")
  const [loadError, setLoadError] = useState("")
  const validName = !!filename.trim() && !/[/\\]/.test(filename) && !filename.includes("\0") && ![".", ".."].includes(filename.trim())

  useEffect(() => {
    let cancelled = false
    setFolders(null)
    setLoadError("")
    setError("")
    void listSandboxWorkspace(threadId, directory).then(
      ({ entries }) => {
        if (!cancelled) setFolders(entries.filter((item) => item.kind === "directory"))
      },
      (e) => {
        if (!cancelled) setLoadError(e instanceof Error ? e.message : t("Request failed"))
      },
    )
    return () => { cancelled = true }
  }, [threadId, directory, t])

  async function save() {
    if (saving || !folders || !validName) return
    setSaving(true)
    setError("")
    try {
      const result = await saveWorkspaceCopy(threadId, source, directory, filename.trim())
      toast.success(t("Saved to {{path}}", { path: result.path }))
      window.dispatchEvent(new Event("workspace-files-updated"))
      close()
    } catch (e) {
      setError(e instanceof ApiError && e.status === 409
        ? t("This name is already in use. Choose another name.")
        : e instanceof Error ? e.message : t("Request failed"))
    } finally {
      setSaving(false)
    }
  }

  return (
    <DialogContent className="max-h-[90dvh] w-[calc(100%-2rem)] overflow-y-auto" showCloseButton={!saving}>
      <DialogHeader>
        <DialogTitle>{t("Save a copy to workspace")}</DialogTitle>
        <DialogDescription>{t("Choose a folder and a new file name. Existing files are kept.")}</DialogDescription>
      </DialogHeader>
      <div className="min-w-0 rounded-lg border border-border">
        <div className="flex items-center gap-2 border-b border-border p-2">
          <Button
            type="button" size="icon-sm" variant="ghost"
            aria-label={t("Go to parent folder")}
            disabled={saving || directory === "/workspace"}
            onClick={() => setDirectory(directory.slice(0, directory.lastIndexOf("/")))}
          >
            <ArrowUp aria-hidden="true" />
          </Button>
          <span className="truncate font-mono text-xs" title={directory}>{directory}</span>
        </div>
        <div className="max-h-44 overflow-auto p-1.5" aria-label={t("Workspace folders")}>
          {folders?.map((folder) => (
            <Button
              type="button" variant="ghost" className="w-full justify-start"
              disabled={saving} key={folder.path} onClick={() => setDirectory(folder.path)}
            >
              <Folder className="size-4 shrink-0" aria-hidden="true" />
              <span className="truncate">{folder.name}</span>
            </Button>
          ))}
          {!loadError && !folders?.length && (
            <p className="p-3 text-center text-xs text-muted-foreground">
              {folders ? t("No subfolders") : t("Loading files")}
            </p>
          )}
        </div>
      </div>
      <div className="grid gap-2">
        <Label htmlFor={nameId}>{t("File name")}</Label>
        <Input
          id={nameId} value={filename} maxLength={255} disabled={saving} aria-invalid={!validName}
          onChange={(event) => { setFilename(event.target.value); setError("") }}
        />
      </div>
      {(loadError || error) && <p role="alert" className="text-sm text-destructive">{loadError || error}</p>}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={close} disabled={saving}>{t("Cancel")}</Button>
        <Button type="button" disabled={saving || !validName || !folders} onClick={() => void save()}>
          {saving && <LoaderCircle className="size-4 motion-safe:animate-spin" aria-hidden="true" />}
          {t("Save")}
        </Button>
      </DialogFooter>
    </DialogContent>
  )
}
