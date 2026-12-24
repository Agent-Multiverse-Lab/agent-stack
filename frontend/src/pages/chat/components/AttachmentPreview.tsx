import { useEffect, useState } from "react"
import { Download, LoaderCircle } from "lucide-react"
import { useParams } from "react-router"

import { downloadChatAttachment } from "@/api/attachment"
import { createImageObjectUrl, FileContentViewer } from "@/components/common/file-content-viewer"
import { Button } from "@/components/ui/button"
import {
  DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog"
import { useTranslation } from "@/i18n"
import { downloadFileBlob, formatArtifactSize, isImageArtifact } from "@/pages/chat/artifacts"
import { SaveWorkspaceCopy } from "@/pages/chat/components/SaveWorkspaceCopy"
import type { ChatAttachment } from "@/pages/chat/types"

const PREVIEW_BYTES = 200_000

type Preview = {
  blob: Blob
  content: string
  imageUrl?: string
  truncated?: boolean
}

export function AttachmentPreview({ attachment }: { attachment: ChatAttachment }) {
  const { t } = useTranslation()
  const { threadId } = useParams()
  const { file_id: id, file_name: name, file_size: size } = attachment
  const image = isImageArtifact(name)
  const canPreview = image || /\.(txt|md|markdown|json|csv|html?|svg)$/i.test(name)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [error, setError] = useState("")
  const [downloading, setDownloading] = useState(false)

  useEffect(() => {
    if (!canPreview) return
    const request = new AbortController()
    let imageUrl: string | undefined
    async function load() {
      try {
        const blob = await downloadChatAttachment(id, request.signal)
        if (request.signal.aborted) return
        if (image) {
          imageUrl = createImageObjectUrl(blob, name)
          setPreview({ blob, imageUrl, content: "" })
        } else {
          const content = await blob.slice(0, PREVIEW_BYTES).text()
          if (!request.signal.aborted) setPreview({ blob, content, truncated: blob.size > PREVIEW_BYTES })
        }
      } catch (e) {
        if (!request.signal.aborted) setError(e instanceof Error ? e.message : t("Request failed"))
      }
    }
    void load()
    return () => {
      request.abort()
      if (imageUrl) URL.revokeObjectURL(imageUrl)
    }
  }, [canPreview, id, image, name, t])

  async function download() {
    setDownloading(true)
    try {
      downloadFileBlob(preview?.blob ?? await downloadChatAttachment(id), name)
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Request failed"))
    } finally {
      setDownloading(false)
    }
  }

  const loading = canPreview && !preview && !error
  return (
    <DialogContent className="max-h-[90dvh] w-[calc(100%-2rem)] max-w-2xl overflow-auto">
      <DialogHeader className="min-w-0 pr-8">
        <DialogTitle className="truncate" title={name}>{name}</DialogTitle>
        <DialogDescription>{formatArtifactSize(size)}</DialogDescription>
      </DialogHeader>
      <div className="max-h-[58dvh] min-w-0 overflow-auto rounded-lg border border-border">
        {canPreview || error ? (
          <FileContentViewer
            path={name} viewMode="source" content={preview?.content ?? ""} imageUrl={preview?.imageUrl}
            loading={loading} error={error} truncated={preview?.truncated}
          />
        ) : (
          <p className="p-6 text-center text-sm text-muted-foreground">{t("Download this file to view its contents.")}</p>
        )}
      </div>
      <DialogFooter>
        {threadId && <SaveWorkspaceCopy threadId={threadId} source={{ file_id: id }} name={name} />}
        <Button type="button" disabled={loading || downloading} onClick={() => void download()}>
          {downloading ? <LoaderCircle className="size-4 motion-safe:animate-spin" /> : <Download className="size-4" />}
          {t("Download")}
        </Button>
      </DialogFooter>
    </DialogContent>
  )
}
