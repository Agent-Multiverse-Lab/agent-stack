import { useEffect, useState } from "react"
import { X } from "lucide-react"

import { FileTypeIcon } from "@/components/common/FileTypeIcon"

import { Button } from "@/components/ui/button"
import { Dialog, DialogTrigger } from "@/components/ui/dialog"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useTranslation } from "@/i18n"
import { formatArtifactSize, isImageArtifact } from "@/pages/chat/artifacts"
import { AttachmentPreview } from "@/pages/chat/components/AttachmentPreview"
import type { ChatAttachment } from "@/pages/chat/types"

export function Attachment({
  attachment, remove, fullWidth,
}: {
  attachment: ChatAttachment
  remove?: (id: string) => void
  fullWidth?: boolean
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [brokenThumbnail, setBrokenThumbnail] = useState(false)

  useEffect(() => {
    setBrokenThumbnail(false)
  }, [attachment.access_url])
  const available = !("available" in attachment) || attachment.available
  const name = attachment.file_name
  const thumbnail = available && isImageArtifact(name) && !brokenThumbnail && attachment.access_url
  return (
    <li className={`relative min-w-0 shrink-0 ${fullWidth ? "w-full" : "w-[220px]"}`}>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogTrigger
          render={<Button type="button" variant="ghost" />}
          disabled={!available}
          aria-label={t("Preview {{name}}", { name })}
          title={name}
          className={`grid h-auto w-full grid-cols-[auto_minmax(0,1fr)] gap-3 rounded-xl border border-border bg-background px-3 py-2.5 text-left ${remove ? "pr-[34px]" : ""}`}
        >
          <span className="grid size-9 place-items-center overflow-hidden rounded-lg bg-muted text-muted-foreground" aria-hidden="true">
            {thumbnail ? (
              <img src={thumbnail} alt="" onError={() => setBrokenThumbnail(true)} className="size-full object-cover" />
            ) : <FileTypeIcon name={name} className="size-5" />}
          </span>
          <span className="min-w-0">
            <strong className="block truncate text-sm leading-snug font-semibold">{name}</strong>
            <span className="block truncate text-xs font-normal text-muted-foreground">
              {available ? formatArtifactSize(attachment.file_size) : t("Attachment unavailable")}
            </span>
          </span>
        </DialogTrigger>
        {open && available && <AttachmentPreview key={attachment.file_id} attachment={attachment} />}
      </Dialog>
      {remove && (
        <Tooltip>
          <TooltipTrigger
            render={<Button variant="ghost" size="icon-sm" />}
            type="button"
            className="absolute top-1.5 right-1.5 size-5 rounded-full text-muted-foreground hover:bg-muted hover:text-foreground"
            aria-label={t("Remove attachment {{name}}", { name })}
            onClick={() => remove(attachment.file_id)}
          >
            <X size={14} />
          </TooltipTrigger>
          <TooltipContent>{t("Remove attachment {{name}}", { name })}</TooltipContent>
        </Tooltip>
      )}
    </li>
  )
}
