import { useEffect, useRef, useState } from "react"
import { Rows3 } from "lucide-react"

import { getKnowledgeFileChunks } from "@/api/knowledge"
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
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import type { KnowledgeChunk } from "@/api/knowledge"
import { ChunkCard } from "@/pages/knowledge/components/ChunkCard"

const PAGE_SIZE = 20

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
  const [chunks, setChunks] = useState<KnowledgeChunk[]>([])
  const [hasMore, setHasMore] = useState(false)
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState("")
  const [loadMoreError, setLoadMoreError] = useState("")
  const [reload, setReload] = useState(0)

  const requestRef = useRef(0)
  const activeTargetRef = useRef<{ open: boolean; kbId: string; fileId: string | null }>({
    open: false,
    kbId,
    fileId
  })
  const loadMoreInFlightRef = useRef(false)

  useEffect(() => {
    activeTargetRef.current = { open, kbId, fileId }
    const generation = ++requestRef.current
    loadMoreInFlightRef.current = false
    setLoadingMore(false)
    setLoadMoreError("")
    if (!open || !fileId) {
      setChunks([])
      setHasMore(false)
      setError("")
      setLoading(false)
      return
    }
    const targetKbId = kbId
    const targetFileId = fileId
    setChunks([])
    setHasMore(false)
    setError("")
    setLoading(true)
    getKnowledgeFileChunks(targetKbId, targetFileId, PAGE_SIZE, 0)
      .then((result) => {
        const current = activeTargetRef.current
        if (
          requestRef.current !== generation ||
          !current.open ||
          current.kbId !== targetKbId ||
          current.fileId !== targetFileId
        ) return
        setChunks(result.chunks)
        setHasMore(result.has_more)
      })
      .catch((caught: unknown) => {
        const current = activeTargetRef.current
        if (
          requestRef.current !== generation ||
          !current.open ||
          current.kbId !== targetKbId ||
          current.fileId !== targetFileId
        ) return
        setError(caught instanceof Error ? caught.message : t("Request failed"))
      })
      .finally(() => {
        const current = activeTargetRef.current
        if (
          requestRef.current === generation &&
          current.open &&
          current.kbId === targetKbId &&
          current.fileId === targetFileId
        ) {
          setLoading(false)
        }
      })
    return () => {
      requestRef.current += 1
      loadMoreInFlightRef.current = false
    }
  }, [open, kbId, fileId, reload, t])

  async function loadMore() {
    if (!open || !fileId || loadingMore || loadMoreInFlightRef.current) return
    const targetKbId = kbId
    const targetFileId = fileId
    const generation = requestRef.current
    const offset = chunks.length
    loadMoreInFlightRef.current = true
    setLoadingMore(true)
    setLoadMoreError("")
    try {
      const result = await getKnowledgeFileChunks(targetKbId, targetFileId, PAGE_SIZE, offset)
      const current = activeTargetRef.current
      if (
        requestRef.current !== generation ||
        !current.open ||
        current.kbId !== targetKbId ||
        current.fileId !== targetFileId
      ) return
      setChunks((prev) => [...prev, ...result.chunks])
      setHasMore(result.has_more)
    } catch (caught) {
      const current = activeTargetRef.current
      if (
        requestRef.current !== generation ||
        !current.open ||
        current.kbId !== targetKbId ||
        current.fileId !== targetFileId
      ) return
      setLoadMoreError(caught instanceof Error ? caught.message : t("Request failed"))
    } finally {
      const current = activeTargetRef.current
      if (
        requestRef.current === generation &&
        current.open &&
        current.kbId === targetKbId &&
        current.fileId === targetFileId
      ) {
        loadMoreInFlightRef.current = false
        setLoadingMore(false)
      }
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[85vh] max-w-3xl flex-col">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <span className="grid size-8 shrink-0 place-items-center rounded-md border border-border bg-muted text-primary">
              <FileTypeIcon name={fileName ?? ""} className="size-4" />
            </span>
            <span className="min-w-0 truncate" title={fileName ?? undefined}>
              {fileName || t("Document chunks")}
            </span>
          </DialogTitle>
          <DialogDescription>
            {t("Indexed chunks of this document")} ·{" "}
            {t("{{count}} chunks loaded", { count: chunks.length })}
            {hasMore ? ` · ${t("More chunks available")}` : ""}
          </DialogDescription>
        </DialogHeader>
        <div className="-mx-1 min-h-48 flex-1 overflow-y-auto px-1">
          {loading ? (
            <div
              className="grid min-h-40 place-items-center text-muted-foreground"
              role="status"
              aria-label={t("Loading chunks")}
            >
              <Spinner className="size-5" />
            </div>
          ) : error ? (
            <Empty className="min-h-40">
              <EmptyMedia>
                <Rows3 />
              </EmptyMedia>
              <EmptyTitle>{t("Unable to load chunks")}</EmptyTitle>
              <EmptyDescription role="alert">{error}</EmptyDescription>
              <div className="flex items-center gap-2">
                <Button
                  variant="outline"
                  onClick={() => setReload((value) => value + 1)}
                >
                  {t("Retry")}
                </Button>
                <Button
                  variant="ghost"
                  onClick={() => onOpenChange(false)}
                >
                  {t("Close")}
                </Button>
              </div>
            </Empty>
          ) : chunks.length && fileId ? (
            <div className="grid gap-2.5 py-1">
              {chunks.map((chunk, index) => (
                <ChunkCard
                  key={chunk.chunk_id || `${chunk.chunk_index}-${index}`}
                  kbId={kbId}
                  fileId={fileId}
                  chunk={chunk}
                  position={index + 1}
                />
              ))}
              {loadMoreError ? (
                <div role="alert" className="flex items-center justify-between gap-3 rounded-md border border-border px-3 py-2 text-xs text-destructive">
                  <span>{loadMoreError}</span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={loadingMore}
                    onClick={loadMore}
                  >
                    {loadingMore && <Spinner />}
                    {t("Retry")}
                  </Button>
                </div>
              ) : hasMore && (
                <Button
                  type="button"
                  variant="outline"
                  className="mx-auto"
                  disabled={loadingMore}
                  onClick={loadMore}
                >
                  {loadingMore && <Spinner />}
                  {t("Load more chunks")}
                </Button>
              )}
            </div>
          ) : (
            <Empty className="min-h-40">
              <EmptyMedia>
                <Rows3 />
              </EmptyMedia>
              <EmptyTitle>{t("No chunks yet")}</EmptyTitle>
              <EmptyDescription>
                {t("Parse and index this document to build searchable chunks.")}
              </EmptyDescription>
            </Empty>
          )}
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
