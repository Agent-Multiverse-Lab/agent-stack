import { useState } from "react"
import { BookOpen, Sparkles } from "lucide-react"

import type { KnowledgeChunkHit } from "@/api/knowledge"
import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"
import { formatScore } from "@/pages/knowledge/lib/format"
import { CopyChunkButton } from "./CopyChunkButton"

export function ChunkCard({
  chunk,
  position,
  selected,
  onPreview
}: {
  chunk: KnowledgeChunkHit
  position: number
  selected: boolean
  onPreview: () => void
}) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(false)
  const content = chunk.content ?? ""
  const collapsible = content.length > 260 || content.split("\n").length > 5
  const start = chunk.source?.start_line
  const end = chunk.source?.end_line

  return (
    <article className={`overflow-hidden rounded-lg border bg-card ${selected ? "border-primary" : "border-border"}`}>
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-muted/35 px-3 py-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className="font-mono text-[11px] font-semibold text-primary tabular-nums">
            #{String(position).padStart(2, "0")}
          </span>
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
          {chunk.chunk_id && <CopyChunkButton value={chunk.chunk_id} />}
        </div>
      </header>
      <div className="px-3 py-3">
        <p
          className={`[overflow-wrap:anywhere] whitespace-pre-wrap text-[13px] leading-6 ${collapsible && !expanded ? "line-clamp-6" : ""}`}
        >
          {chunk.highlights?.length && chunk.highlights.map(part => part.text).join("") === content
            ? chunk.highlights.map((part, i) => part.matched
              ? <mark key={i} className="bg-selection font-medium text-selection-foreground">{part.text}</mark>
              : part.text)
            : content || t("No chunk content")}
        </p>
        <div className="mt-2 flex items-center justify-between gap-2">
          <Button variant={selected ? "secondary" : "ghost"} size="sm" className="text-xs text-primary"
            aria-pressed={selected} onClick={onPreview}>
            <BookOpen />{t("View document")}
            {start && <span className="tabular-nums">L{start}{end && end !== start && `–${end}`}</span>}
          </Button>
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
