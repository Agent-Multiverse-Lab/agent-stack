import { useState } from "react"
import { FolderPlus } from "lucide-react"

import { createWorkspaceDirectory } from "@/api/workspace"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { useTranslation } from "@/i18n"

export function NewFolder({ parent, onCreated }: { parent: string; onCreated: (path: string) => void }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [name, setName] = useState("")
  const [error, setError] = useState("")
  const [saving, setSaving] = useState(false)
  const valid = Boolean(name.trim()) && !/[/\\]|^\.{1,2}$/.test(name.trim())

  async function create() {
    if (!valid || saving) return
    setSaving(true)
    setError("")
    try {
      const folder = await createWorkspaceDirectory(`${parent}/${name.trim()}`)
      setOpen(false)
      onCreated(folder.path)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Request failed"))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => {
      if (saving) return
      setOpen(next)
      setError("")
      setName("")
    }}>
      <DialogTrigger render={<Button type="button" variant="ghost" size="sm" />}>
        <FolderPlus />{t("New folder")}
      </DialogTrigger>
      <DialogContent showCloseButton={!saving}>
        <DialogHeader>
          <DialogTitle>{t("New folder")}</DialogTitle>
          <DialogDescription className="break-all">{parent}</DialogDescription>
        </DialogHeader>
        <form onSubmit={(event) => {
          event.stopPropagation()
          event.preventDefault()
          void create()
        }}>
          <Input autoFocus aria-label={t("Folder name")} placeholder={t("Folder name")} disabled={saving} value={name} onChange={(event) => setName(event.target.value)} />
          {error && <p role="alert" className="mt-2 text-sm text-destructive">{error}</p>}
          <DialogFooter className="mt-4">
            <Button type="button" variant="ghost" disabled={saving} onClick={() => setOpen(false)}>{t("Cancel")}</Button>
            <Button type="submit" disabled={!valid || saving}>{t("Create")}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
