import { useRef, useState } from "react"
import { FilePlus, FolderUp, X } from "lucide-react"

import type { KnowledgeFolder, KnowledgeUploadOptions } from "@/api/knowledge"
import { FileTypeIcon } from "@/components/common/FileTypeIcon"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { formatFileSize } from "@/pages/knowledge/lib/format"
import { FolderSelect } from "./KnowledgeFolderSidebar"

interface Props {
  folders: KnowledgeFolder[]
  initialFolder: string | null
  accept: string
  busy: boolean
  modelUnavailable: boolean
  onUpload: (selected: File[], target: string | null, options: KnowledgeUploadOptions) => Promise<File[]>
  onClose: () => void
}

export function FileUploadDialog({ folders, initialFolder, accept, busy, modelUnavailable, onUpload, onClose }: Props) {
  const { t } = useTranslation()
  const filesInput = useRef<HTMLInputElement>(null)
  const folderInput = useRef<HTMLInputElement>(null)
  const [files, setFiles] = useState<File[]>([])
  const [target, setTarget] = useState(initialFolder)
  const [parse, setParse] = useState(true)
  const [index, setIndex] = useState(false)
  const [retry, setRetry] = useState(false)

  function addFiles(event: React.ChangeEvent<HTMLInputElement>) {
    const added = Array.from(event.target.files ?? [])
    setRetry(false)
    setFiles(current => [...current, ...added])
    event.target.value = ""
  }

  async function upload() {
    const remaining = await onUpload(files, target, parse ? { auto_parse: true, auto_index: index } : { auto_parse: false })
    if (!remaining.length) return onClose()
    setFiles(remaining)
    setRetry(true)
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
      <DialogContent showCloseButton={!busy} className="max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t("Upload options")}</DialogTitle>
          <DialogDescription>{t("Choose a destination and how to process this upload. Each file can be up to 100 MB.")}</DialogDescription>
        </DialogHeader>
        <Label className="grid min-w-0 gap-2">{t("Target folder")}
          <FolderSelect folders={folders} value={target} onChange={setTarget} />
        </Label>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" disabled={busy} onClick={() => filesInput.current?.click()}><FilePlus />{t("Choose files")}</Button>
          <Button variant="outline" size="sm" disabled={busy} onClick={() => folderInput.current?.click()}><FolderUp />{t("Choose folder")}</Button>
          <Input type="file" multiple className="hidden" ref={filesInput} accept={accept} aria-label={t("Add files to upload")} onChange={addFiles} />
          <Input type="file" multiple className="hidden" ref={folderInput} {...{ webkitdirectory: "" }} aria-label={t("Add folder to upload")} onChange={addFiles} />
        </div>
        {files.length > 0 && (
          <div className="max-h-48 min-w-0 overflow-y-auto rounded-md border border-border px-2">
            {files.map((file, i) => (
              <div key={i} className="flex items-center gap-2 py-1.5 text-xs">
                <FileTypeIcon name={file.name} className="size-4" />
                <span className="flex-1 truncate" title={file.webkitRelativePath || file.name}>{file.webkitRelativePath || file.name}</span>
                <span className="text-muted-foreground">{formatFileSize(file.size)}</span>
                <Button variant="ghost" size="icon-xs" aria-label={t("Remove file {{name}}", { name: file.name })} disabled={busy}
                  onClick={() => setFiles(files.filter((_, j) => j !== i))}><X /></Button>
              </div>
            ))}
          </div>
        )}
        {retry && files.length > 0 && <p role="alert" className="text-xs text-destructive">{t("Only files that failed to upload remain in the list.")}</p>}
        <div className="grid gap-3">
          <Label><Checkbox disabled={busy} checked={parse} onCheckedChange={v => setParse(!!v)} />{t("Parse after upload")}</Label>
          <Label><Checkbox disabled={busy || !parse || modelUnavailable} checked={parse && index}
            onCheckedChange={v => setIndex(!!v)} />{t("Build index after parsing")}</Label>
        </div>
        <DialogFooter>
          <Button variant="outline" disabled={busy} onClick={onClose}>{t("Cancel")}</Button>
          <Button disabled={!files.length || busy || (parse && index && modelUnavailable)} onClick={upload}>
            {busy && <Spinner />}{files.length === 1 ? t("Upload 1 file") : t("Upload {{count}} files", { count: files.length })}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
