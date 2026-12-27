import { useEffect, useState } from "react"
import { Download, ImageIcon } from "lucide-react"
import { downloadSandboxFile } from "@/api/sandbox"
import { createImageObjectUrl } from "@/components/common/file-content-viewer"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogTitle, DialogTrigger } from "@/components/ui/dialog"
import { useTranslation } from "@/i18n"
import { artifactName, downloadFileBlob } from "@/pages/chat/artifacts"
import type { ImagePreview } from "@/pages/chat/image-result"

/** 由调用方按会话和路径设置 key，切换会话时立即丢弃上一次预览。 */
export function ImageTool({ image, prompt }: { image: ImagePreview; prompt: string }) {
  const { threadId } = image
  const { t } = useTranslation()
  const [preview, setPreview] = useState<{ url: string; blob: Blob } | null>(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const name = artifactName(image.path)
  const alt = prompt.trim() || name

  useEffect(() => {
    const controller = new AbortController()
    let url: string | undefined
    void downloadSandboxFile(threadId, image.path, controller.signal)
      .then((blob) => {
        if (controller.signal.aborted) return
        if (!blob.size || blob.size > 10 * 1024 * 1024 ||
          !["application/octet-stream", "image/jpeg", "image/png", "image/webp"].includes(blob.type)) {
          setFailed(true)
          return
        }
        url = createImageObjectUrl(blob, image.path)
        setPreview({ url, blob })
      })
      .catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => {
      controller.abort()
      if (url) URL.revokeObjectURL(url)
    }
  }, [threadId, image.path, attempt])

  return (
    <figure className="m-0 grid min-w-0 gap-2">
      {failed ? (
        <div role="alert" className="flex items-center gap-2 text-destructive">
          {t("Preview failed")}
          <Button type="button" size="xs" variant="outline" onClick={() => {
            setPreview(null)
            setFailed(false)
            setAttempt(attempt + 1)
          }}>{t("Retry")}</Button>
        </div>
      ) : preview ? (
        <Dialog>
          <DialogTrigger
            render={<Button type="button" variant="ghost" />}
            className="h-auto w-full cursor-zoom-in p-0" aria-label={t("Preview {{name}}", { name })}
          >
            <img className="max-h-48 max-w-full rounded-md object-contain" src={preview.url} alt={alt}
              onError={() => setFailed(true)} />
          </DialogTrigger>
          <DialogContent className="max-w-[92vw]">
            <DialogTitle className="truncate pr-6 text-sm">{name}</DialogTitle>
            <img className="mx-auto max-h-[78vh] max-w-full object-contain" src={preview.url} alt={alt} />
          </DialogContent>
        </Dialog>
      ) : <span role="status">{t("Loading preview…")}</span>}
      <figcaption className="flex min-w-0 items-center gap-2">
        <ImageIcon aria-hidden className="size-4 shrink-0 text-muted-foreground" />
        <span className="min-w-0 flex-1 truncate" title={image.path}>{name}</span>
        <span className="shrink-0 text-muted-foreground tabular-nums">{image.width} × {image.height}</span>
        {preview && !failed && (
          <Button type="button" variant="ghost" size="icon-sm" aria-label={t("Download {{name}}", { name })}
            onClick={() => downloadFileBlob(preview.blob, name)}>
            <Download aria-hidden />
          </Button>
        )}
      </figcaption>
    </figure>
  )
}
