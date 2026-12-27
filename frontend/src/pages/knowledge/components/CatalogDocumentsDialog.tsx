import { useEffect, useState } from "react"
import { Download, Trash2 } from "lucide-react"
import { toast } from "sonner"

import type { CatalogBase } from "@/api/knowledge-catalog"
import { deleteCatalogDocument, downloadCatalogDocument, listCatalogDocuments, processCatalogDocuments } from "@/api/knowledge-catalog-documents"
import type { CatalogDocument, CatalogDocuments } from "@/api/knowledge-catalog-documents"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"

export function CatalogDocumentsDialog({ base, onClose }: { base: CatalogBase; onClose: () => void }) {
  const { t } = useTranslation()
  const [page, setPage] = useState(1)
  const [reload, setReload] = useState(0)
  const [data, setData] = useState<CatalogDocuments>()
  const [error, setError] = useState("")
  const [busy, setBusy] = useState(false)
  const [target, setTarget] = useState<CatalogDocument>()
  const id = base.kb_id

  useEffect(() => {
    let active = true
    setData(undefined)
    setError("")
    listCatalogDocuments(id, page).then(result => {
      if (active) setData(result)
    }).catch((caught: unknown) => {
      if (active) setError(caught instanceof Error ? caught.message : t("Request failed"))
    })
    return () => { active = false }
  }, [id, page, reload, t])

  async function run(operation: () => Promise<unknown>, success?: string) {
    if (busy) return
    setBusy(true)
    try {
      await operation()
      if (success) {
        toast.success(success)
        if (target && page > 1 && data?.files.length === 1) setPage(page - 1)
        else setReload(value => value + 1)
        setTarget(undefined)
      }
    } catch (caught) {
      toast.error(caught instanceof Error ? caught.message : t("Request failed"))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
      <DialogContent className="max-h-[85vh] overflow-auto sm:max-w-2xl" showCloseButton={!busy}>
        <DialogHeader>
          <DialogTitle className="truncate pr-8">{base.name}</DialogTitle>
          <DialogDescription>{t("Documents in all folders")}</DialogDescription>
        </DialogHeader>
        {target && base.can_manage ? <>
          <p className="break-words">{t("Permanently delete “{{filename}}”?", { filename: target.filename })}</p>
          <DialogFooter>
            <Button variant="ghost" disabled={busy} onClick={() => setTarget(undefined)}>{t("Cancel")}</Button>
            <Button variant="destructive" disabled={busy} onClick={() => run(() => deleteCatalogDocument(id, target.file_id), t("File deleted"))}>{t("Delete file")}</Button>
          </DialogFooter>
        </> : error ? (
          <div role="alert" className="flex items-center justify-between gap-2 text-destructive">
            {error}<Button variant="outline" onClick={() => setReload(value => value + 1)}>{t("Retry")}</Button>
          </div>
        ) : !data ? <Spinner aria-label={t("Loading")} /> : <>
          {base.can_manage && data.total > 0 && (
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" size="sm" disabled={busy} onClick={() => run(() => processCatalogDocuments(id, "parse-pending"), t("Task submitted"))}>{t("Parse pending files")}</Button>
              <Button variant="outline" size="sm" disabled={busy} onClick={() => run(() => processCatalogDocuments(id, "index-pending"), t("Task submitted"))}>{t("Index pending files")}</Button>
            </div>
          )}
          {!data.files.length && <p className="py-6 text-center text-muted-foreground">{t("No documents found")}</p>}
          <ul className="min-w-0 divide-y divide-border">
            {data.files.map(file => (
              <li key={file.file_id} className="flex min-w-0 items-center gap-2 py-2">
                <span className="min-w-0 flex-1 truncate" title={file.filename}>{file.filename}</span>
                <Badge variant="outline">{t(file.status)}</Badge>
                <Button variant="ghost" size="icon-sm" aria-label={t("Download")} disabled={busy} onClick={() => run(() => downloadCatalogDocument(id, file))}><Download /></Button>
                {base.can_manage && <Button variant="ghost" size="icon-sm" className="text-destructive" aria-label={t("Delete file")} disabled={busy} onClick={() => setTarget(file)}><Trash2 /></Button>}
              </li>
            ))}
          </ul>
          <DialogFooter className="items-center">
            <span className="mr-auto text-xs text-muted-foreground">{t("Page {{page}} · {{count}} files", { page, count: data.total })}</span>
            <Button variant="outline" size="sm" disabled={busy || page === 1} onClick={() => setPage(page - 1)}>{t("Previous page")}</Button>
            <Button variant="outline" size="sm" disabled={busy || !data.has_more} onClick={() => setPage(page + 1)}>{t("Next page")}</Button>
          </DialogFooter>
        </>}
      </DialogContent>
    </Dialog>
  )
}
