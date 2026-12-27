import { useEffect, useState } from "react"
import { Rows3, Search, X } from "lucide-react"

import { getKnowledgeFileChunks, type KnowledgeChunk } from "@/api/knowledge"
import { SourceButton } from "@/components/common/DocumentReader"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { CopyChunkButton } from "./CopyChunkButton"

const PAGE_SIZE = 20

interface ChunkBrowserProps {
  kbId: string
  fileId: string
  indexed?: boolean
}

export function ChunkBrowser(props: ChunkBrowserProps) {
  return <DocumentChunks key={JSON.stringify([props.kbId, props.fileId])} {...props} />
}

function DocumentChunks({ kbId, fileId, indexed = true }: ChunkBrowserProps) {
  const { t } = useTranslation()
  const [chunks, setChunks] = useState<KnowledgeChunk[]>([])
  const [offset, setOffset] = useState<number | null>(0)
  const [hasMore, setHasMore] = useState(false)
  const [error, setError] = useState("")
  const [query, setQuery] = useState("")
  const [selectedId, setSelectedId] = useState<string>()
  const loading = offset !== null

  useEffect(() => {
    if (offset === null) return
    let active = true
    setError("")
    getKnowledgeFileChunks(kbId, fileId, PAGE_SIZE, offset)
      .then(result => {
        if (!active) return
        setChunks(current => [...current, ...result.chunks])
        setHasMore(result.has_more)
      })
      .catch((caught: unknown) => {
        if (active) setError(caught instanceof Error ? caught.message : t("Request failed"))
      })
      .finally(() => { if (active) setOffset(null) })
    return () => { active = false }
  }, [kbId, fileId, offset, t])

  const term = query.trim().toLowerCase()
  const matches = term ? chunks.filter(chunk =>
    chunk.chunk_id.toLowerCase().includes(term) || chunk.content.toLowerCase().includes(term)
  ) : chunks
  const selected = matches.find(chunk => chunk.chunk_id === selectedId) ?? matches[0]
  const retry = (
    <Button type="button" variant="outline" size="sm" disabled={loading} onClick={() => setOffset(chunks.length)}>
      {t("Retry")}
    </Button>
  )

  if (chunks.length === 0) {
    if (loading) return (
      <div className="grid h-full place-items-center text-muted-foreground" role="status" aria-label={t("Loading chunks")}>
        <Spinner className="size-5" />
      </div>
    )
    return (
      <Empty className="h-full">
        <EmptyMedia><Rows3 /></EmptyMedia>
        {error ? <>
          <EmptyTitle>{t("Unable to load chunks")}</EmptyTitle>
          <EmptyDescription role="alert">{error}</EmptyDescription>
          {retry}
        </> : <>
          <EmptyTitle>{indexed ? t("No chunks yet") : t("No indexed chunks")}</EmptyTitle>
          <EmptyDescription>
            {indexed ? t("No chunks were returned for this document.") : t("This document has not been indexed yet. Parse and index it first.")}
          </EmptyDescription>
        </>}
      </Empty>
    )
  }

  return (
    <div className="@container h-full min-h-0">
      <div className="grid h-full min-h-0 grid-rows-2 @xl:grid-cols-[minmax(220px,32%)_minmax(0,1fr)] @xl:grid-rows-1">
        <section className="flex min-h-0 min-w-0 flex-col border-b @xl:border-r @xl:border-b-0" aria-label={t("Chunk list")}>
          <div className="grid gap-2 border-b p-3">
            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input className="h-8 px-8 text-xs" value={query} onChange={event => setQuery(event.target.value)}
                aria-label={t("Search loaded chunks")} placeholder={t("Search by text or chunk ID")} />
              {query && <Button type="button" variant="ghost" size="icon-xs" className="absolute top-1 right-1"
                aria-label={t("Clear search")} onClick={() => setQuery("")}><X /></Button>}
            </div>
            <p className="text-[11px] text-muted-foreground tabular-nums" role="status">
              {term ? t("{{matches}} matches in {{loaded}} loaded chunks", { matches: matches.length, loaded: chunks.length })
                : t("{{count}} chunks loaded", { count: chunks.length })}
            </p>
          </div>
          <ul className="min-h-0 flex-1 divide-y overflow-y-auto">
            {matches.map(chunk => (
              <li key={chunk.chunk_id}>
                <Button type="button" variant="ghost" aria-pressed={chunk === selected}
                  className="flex h-auto w-full min-w-0 flex-col items-stretch rounded-none border-0 px-3 py-3 text-left text-xs whitespace-normal focus-visible:ring-inset aria-pressed:bg-selection aria-pressed:text-selection-foreground"
                  onClick={() => setSelectedId(chunk.chunk_id)}>
                  <span className="flex min-w-0 items-center gap-2">
                    <span className="shrink-0 font-medium">{t("Chunk")} {chunk.chunk_index + 1}</span>
                    <code className="truncate text-[11px] text-muted-foreground">{chunk.chunk_id}</code>
                  </span>
                  <span className="line-clamp-2 leading-5 [overflow-wrap:anywhere]">{chunk.content.slice(0, 160) || t("No chunk content")}</span>
                </Button>
              </li>
            ))}
          </ul>
          {error ? (
            <div role="alert" className="flex flex-wrap items-center justify-between gap-2 border-t p-3 text-xs text-destructive">
              <span>{error}</span>{retry}
            </div>
          ) : hasMore && (
            <Button type="button" variant="outline" className="m-2 text-xs" disabled={loading} onClick={() => setOffset(chunks.length)}>
              {loading && <Spinner />}{t("Load more chunks")}
            </Button>
          )}
        </section>
        {selected ? (
          <section key={selected.chunk_id} aria-label={t("Full chunk text")} className="flex min-h-0 min-w-0 flex-col">
            <header className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-3">
              <div className="flex min-w-0 items-center gap-1">
                <code className="truncate text-xs" title={selected.chunk_id}>{selected.chunk_id}</code>
                <CopyChunkButton value={selected.chunk_id} />
              </div>
              <div className="flex flex-wrap items-center gap-1">
                <CopyChunkButton value={selected.content} content />
                <SourceButton kbId={kbId} fileId={fileId} source={selected.source} />
              </div>
            </header>
            <pre className="min-h-0 flex-1 overflow-auto p-4 font-mono text-[13px] leading-6 whitespace-pre-wrap [overflow-wrap:anywhere]">
              {selected.content || t("No chunk content")}
            </pre>
          </section>
        ) : (
          <Empty className="min-h-0">
            <EmptyTitle>{t("No matching chunks")}</EmptyTitle>
            <EmptyDescription>{hasMore ? t("More chunks available") : t("Try a different name or keyword.")}</EmptyDescription>
            <Button variant="outline" size="sm" onClick={() => setQuery("")}>{t("Clear search")}</Button>
          </Empty>
        )}
      </div>
    </div>
  )
}
