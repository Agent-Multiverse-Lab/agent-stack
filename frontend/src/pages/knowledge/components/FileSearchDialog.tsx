import { useState } from "react"

import type { KnowledgeFile, KnowledgeFolder } from "@/api/knowledge"
import { FileTypeIcon } from "@/components/common/FileTypeIcon"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { useTranslation } from "@/i18n"
import { formatDateTime, formatFileSize } from "@/pages/knowledge/lib/format"
import { folderPath } from "./KnowledgeFolderSidebar"

interface Props {
  files: KnowledgeFile[]
  folders: KnowledgeFolder[]
  initialQuery: string
  onChoose: (file: KnowledgeFile) => void
  onClose: () => void
}

export function FileSearchDialog({ files, folders, initialQuery, onChoose, onClose }: Props) {
  const { t } = useTranslation()
  const [query, setQuery] = useState(initialQuery)
  const term = query.trim().toLocaleLowerCase()
  const matches = term ? files.filter(file => file.original_file_name.toLocaleLowerCase().includes(term)) : []
  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>{t("Search all folders")}</DialogTitle>
          <DialogDescription>{t("Search by file name and open a document in its folder.")}</DialogDescription>
        </DialogHeader>
        <Input autoFocus value={query} placeholder={t("File name")} aria-label={t("File name")}
          onChange={event => setQuery(event.target.value)}
          onKeyDown={event => {
            if (event.key === "Enter" && !event.nativeEvent.isComposing && matches[0]) {
              event.preventDefault()
              onChoose(matches[0])
            }
          }} />
        {term && (
          <div className="max-h-[50vh] min-w-0 space-y-1 overflow-y-auto">
            {!matches.length && <p className="py-6 text-center text-muted-foreground" role="status">{t("No matching documents")}</p>}
            {matches.slice(0, 100).map(file => {
              const path = folderPath(folders, file.folder_id, t("Root folder"))
              return (
                <Button key={file.file_id} variant="ghost" className="h-auto w-full justify-start gap-3 px-2 py-2 text-left"
                  onClick={() => onChoose(file)}>
                  <FileTypeIcon name={file.original_file_name} className="size-5" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate" title={file.original_file_name}>{file.original_file_name}</span>
                    <span className="block truncate text-xs font-normal text-muted-foreground" title={path}>{path}</span>
                  </span>
                  <span className="text-right text-xs font-normal text-muted-foreground">
                    {formatFileSize(file.file_size)}
                    <span className="hidden sm:block">{formatDateTime(file.updated_at ?? file.created_at)}</span>
                  </span>
                </Button>
              )
            })}
            {matches.length > 100 && <p role="status" className="p-2 text-xs text-muted-foreground">{t("Showing the first 100 matches. Refine your search for more specific results.")}</p>}
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
