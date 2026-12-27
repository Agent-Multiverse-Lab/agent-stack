import { FileTypeIcon } from "@/components/common/FileTypeIcon"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle
} from "@/components/ui/dialog"
import { useTranslation } from "@/i18n"
import { ChunkBrowser } from "./ChunkBrowser"

export function FileChunksDialog({
  kbId,
  fileId,
  fileName,
  open,
  onOpenChange
}: {
  kbId: string
  fileId: string | null
  fileName?: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { t } = useTranslation()

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex h-[80vh] w-[94vw] max-w-5xl flex-col">
        <DialogHeader>
          <DialogTitle className="flex min-w-0 items-center gap-2 pr-6">
            <span className="grid size-8 shrink-0 place-items-center rounded-md border border-border bg-muted text-primary">
              <FileTypeIcon name={fileName ?? ""} className="size-4" />
            </span>
            <span className="min-w-0 truncate" title={fileName ?? undefined}>
              {fileName || t("Document chunks")}
            </span>
          </DialogTitle>
          <DialogDescription>{t("Indexed chunks of this document")}</DialogDescription>
        </DialogHeader>
        <div className="min-h-0 flex-1 overflow-hidden rounded-lg border">
          {open && fileId && <ChunkBrowser kbId={kbId} fileId={fileId} />}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            {t("Close")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
