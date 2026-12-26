import { useEffect, useRef, useState } from "react"
import { Check, Copy, FileText, Sparkles } from "lucide-react"
import { toast } from "sonner"

import type { KnowledgeChunkHit } from "@/api/knowledge"
import { SourceButton } from "@/components/common/DocumentReader"
import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"
import { formatScore } from "@/pages/knowledge/lib/format"

export interface ChunkCardChunk extends Pick<KnowledgeChunkHit, "source" | "score_type" | "highlights"> {
  chunk_id?: string
  chunk_index: number
  content: string
  score?: number | null
  rerank_score?: number | null
  file_name?: string
}

export function ChunkCard({
  chunk,
  position,
  kbId,
  fileId,
  showSource = false
}: {
  chunk: ChunkCardChunk
  position: number
  kbId: string
  fileId: string
  showSource?: boolean
}) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(false)
  const [copied, setCopied] = useState(false)
  const copiedTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const content = chunk.content ?? ""
  const collapsible = content.length > 260 || content.split("\n").length > 5

  useEffect(() => () => {
    clearTimeout(copiedTimerRef.current)
  }, [])

  function handleCopyChunkId() {
    if (!chunk.chunk_id) return
    void navigator.clipboard
      .writeText(chunk.chunk_id)
      .then(() => {
        setCopied(true)
        clearTimeout(copiedTimerRef.current)
        copiedTimerRef.current = setTimeout(() => setCopied(false), 1500)
        toast.success(t("Chunk ID copied"))
      })
      .catch(() => {
        toast.error(t("Unable to copy chunk ID"))
      })
  }

  return (
    <article className="overflow-hidden rounded-lg border border-border bg-card">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-muted/35 px-3 py-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className="font-mono text-[11px] font-semibold text-primary tabular-nums">
            #{String(position).padStart(2, "0")}
          </span>
          {showSource && chunk.file_name && (
            <span className="flex min-w-0 items-center gap-1.5 text-[11px] text-muted-foreground">
              <FileText className="size-3 shrink-0" />
              <span className="truncate">{chunk.file_name}</span>
            </span>
          )}
          <span className="text-[11px] font-medium text-muted-foreground">
            {t("Chunk")} {chunk.chunk_index + 1}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
          {typeof chunk.score === "number" && (
            <span>
              {chunk.score_type === "bm25" ? "BM25" : chunk.score_type === "hybrid" ? t("Hybrid score") : chunk.score_type === "fusion" ? t("Fusion score") : t("Similarity")}{" "}
              <b className="font-medium text-foreground tabular-nums">
                {formatScore(chunk.score)}
              </b>
            </span>
          )}
          {typeof chunk.rerank_score === "number" && (
            <span className="flex items-center gap-1">
              <Sparkles className="size-3" />
              {t("Rerank score")}{" "}
              <b className="font-medium text-foreground tabular-nums">
                {formatScore(chunk.rerank_score)}
              </b>
            </span>
          )}
          {chunk.chunk_id && (
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              aria-label={t("Copy chunk ID")}
              title={t("Copy chunk ID")}
              className="text-muted-foreground hover:text-foreground"
              onClick={handleCopyChunkId}
            >
              {copied ? <Check className="size-3" /> : <Copy className="size-3" />}
            </Button>
          )}
        </div>
      </header>
      <div className="px-3 py-3">
        <p
          className={`break-words whitespace-pre-wrap text-[13px] leading-6 ${collapsible && !expanded ? "line-clamp-6" : ""}`}
        >
          {chunk.highlights?.length && chunk.highlights.map(part => part.text).join("") === content
            ? chunk.highlights.map((part, i) => part.matched
              ? <mark key={i} className="bg-selection font-medium text-selection-foreground">{part.text}</mark>
              : part.text)
            : content || t("No chunk content")}
        </p>
        <div className="mt-2 flex items-center justify-between gap-2">
          <SourceButton kbId={kbId} fileId={fileId} source={chunk.source} />
          {collapsible && (
            <Button
              type="button"
              variant="link"
              size="sm"
              className="h-auto p-0 text-xs"
              aria-expanded={expanded}
              onClick={() => setExpanded((value) => !value)}
            >
              {expanded ? t("Collapse chunk") : t("Expand full chunk")}
            </Button>
          )}
        </div>
      </div>
    </article>
  )
}
