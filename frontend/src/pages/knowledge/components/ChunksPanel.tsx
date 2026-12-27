import { useEffect, useState } from "react"
import { RefreshCw, Rows3 } from "lucide-react"

import { listKnowledgeFiles } from "@/api/knowledge"
import { FileTypeIcon } from "@/components/common/FileTypeIcon"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import type { KnowledgeFile, KnowledgeFileStatus } from "@/api/knowledge"
import { ChunkBrowser } from "@/pages/knowledge/components/ChunkBrowser"
import { formatFileSize } from "@/pages/knowledge/lib/format"

const PROCESSING: KnowledgeFileStatus[] = ["parsing", "indexing", "extracting"]
const INDEXED: KnowledgeFileStatus[] = ["indexed", "extracting", "extracted"]

function statusLabel(status: KnowledgeFileStatus) {
  return status.charAt(0).toUpperCase() + status.slice(1)
}

export function ChunksPanel({ kbId }: { kbId: string }) {
  const { t } = useTranslation()
  const [files, setFiles] = useState<KnowledgeFile[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [loadingFiles, setLoadingFiles] = useState(true)
  const [filesError, setFilesError] = useState("")
  const [filesReload, setFilesReload] = useState(0)

  useEffect(() => {
    let active = true
    setLoadingFiles(true)
    setFilesError("")
    listKnowledgeFiles(kbId)
      .then((items) => {
        if (!active) return
        setFiles(items)
        setSelectedId((current) =>
          items.some((file) => file.file_id === current)
            ? current
            : (items.find((file) => INDEXED.includes(file.status)) ?? items[0])?.file_id ?? null
        )
      })
      .catch((caught: unknown) => {
        if (active) setFilesError(caught instanceof Error ? caught.message : t("Request failed"))
      })
      .finally(() => {
        if (active) setLoadingFiles(false)
      })
    return () => {
      active = false
    }
  }, [kbId, filesReload, t])

  const selected = files.find((file) => file.file_id === selectedId) ?? null
  const indexed = selected ? INDEXED.includes(selected.status) : false

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border px-(--page-padding) py-3">
        <div className="flex items-center gap-2.5">
          <h2 className="text-sm font-medium">{t("Browse chunks")}</h2>
          {!loadingFiles && <Badge variant="secondary" className="rounded-md tabular-nums">{files.length}</Badge>}
        </div>
        <Button variant="ghost" size="sm" onClick={() => setFilesReload((value) => value + 1)}>
          <RefreshCw />{t("Refresh files")}
        </Button>
      </div>
      {filesError && (
        <div role="alert" className="flex items-center justify-between gap-3 border-b border-border px-4 py-2 text-xs text-destructive">
          <span>{filesError}</span>
          <Button variant="ghost" size="sm" onClick={() => setFilesReload((value) => value + 1)}>{t("Retry")}</Button>
        </div>
      )}
      {loadingFiles ? (
        <div className="grid flex-1 place-items-center text-muted-foreground" role="status" aria-label={t("Loading files")}>
          <Spinner className="size-6" />
        </div>
      ) : !files.length ? (
        <Empty className="m-(--page-padding) flex-1">
          <EmptyMedia><Rows3 /></EmptyMedia>
          <EmptyTitle>{t("No documents yet")}</EmptyTitle>
          <EmptyDescription>{t("Upload documents and build their index to inspect chunks here.")}</EmptyDescription>
        </Empty>
      ) : (
        <div className="grid min-h-0 flex-1 overflow-hidden grid-rows-[28%_minmax(0,1fr)] lg:grid-cols-[minmax(180px,22%)_minmax(0,1fr)] lg:grid-rows-1">
          <aside className="min-h-0 overflow-y-auto border-b border-border lg:border-r lg:border-b-0" aria-label={t("Documents")}>
            <ul className="divide-y divide-border">
              {files.map((file) => (
                <li key={file.file_id}>
                  <Button
                    type="button"
                    variant="ghost"
                    className={`h-auto w-full min-w-0 items-start justify-start gap-2.5 rounded-none border-0 px-3 py-3 text-left whitespace-normal hover:bg-accent/50 ${file.file_id === selectedId ? "bg-selection/60" : ""}`}
                    aria-pressed={file.file_id === selectedId}
                    onClick={() => setSelectedId(file.file_id)}
                  >
                    <span className="grid size-8 shrink-0 place-items-center rounded-md border border-border bg-card text-primary">
                      <FileTypeIcon name={file.original_file_name} className="size-4" />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-xs font-medium" title={file.original_file_name}>
                        {file.original_file_name}
                      </span>
                      <span className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px] text-muted-foreground">
                        <Badge
                          variant={file.status === "failed" ? "destructive" : INDEXED.includes(file.status) ? "success" : "outline"}
                          className="h-4 rounded px-1 text-[9px] font-normal"
                        >
                          {PROCESSING.includes(file.status) ? t("Processing") : t(statusLabel(file.status))}
                        </Badge>
                        <span>{formatFileSize(file.file_size)}</span>
                      </span>
                    </span>
                  </Button>
                </li>
              ))}
            </ul>
          </aside>
          <section className="flex min-h-0 min-w-0 flex-col" aria-label={t("Document chunks")}>
            {selected ? (
              <>
                <h3 className="truncate border-b px-4 py-3 text-sm font-medium" title={selected.original_file_name}>
                  {selected.original_file_name}
                </h3>
                <div className="min-h-0 flex-1">
                  <ChunkBrowser kbId={kbId} fileId={selected.file_id} indexed={indexed} />
                </div>
              </>
            ) : (
              <Empty className="min-h-60">
                <EmptyMedia><Rows3 /></EmptyMedia>
                <EmptyTitle>{t("Select a document to inspect its chunks")}</EmptyTitle>
              </Empty>
            )}
          </section>
        </div>
      )}
    </div>
  )
}
