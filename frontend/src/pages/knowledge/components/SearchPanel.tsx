import { Label } from "@/components/ui/label"
import { useEffect, useMemo, useState } from "react"
import { Braces, ChevronDown, Eye, Search, Sparkles, X } from "lucide-react"

import { getKnowledgeSettings, listKnowledgeFiles, searchKnowledgeChunks } from "@/api/knowledge"
import { DocumentReader } from "@/components/common/DocumentReader"
import { FileTypeIcon } from "@/components/common/FileTypeIcon"
import { RetrievalControls } from "./RetrievalControls"
import { Checkbox } from "@/components/ui/checkbox"
import { Badge } from "@/components/ui/badge"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import type { KnowledgeChunkHit, KnowledgeChunkSearchResponse, KnowledgeConfiguration, KnowledgeFile, KnowledgeSearchOptions } from "@/api/knowledge"
import { ChunkCard } from "@/pages/knowledge/components/ChunkCard"
import { FileChunksDialog } from "@/pages/knowledge/components/FileChunksDialog"
import { groupChunksByFile } from "@/pages/knowledge/lib/chunks"

const clampTopK = (value: string) => {
  const parsed = Number(value)
  if (!Number.isFinite(parsed)) return 8
  return Math.min(50, Math.max(1, Math.round(parsed)))
}

export function SearchPanel({ kbId, settingsVersion = 0 }: { kbId: string; settingsVersion?: number }) {
  const [config, setConfig] = useState<KnowledgeConfiguration>()
  const [overrides, setOverrides] = useState<KnowledgeSearchOptions>({})
  const [files, setFiles] = useState<KnowledgeFile[]>([])
  const [fileIds, setFileIds] = useState<string[]>([])
  const [scopeQuery, setScopeQuery] = useState("")
  const [resultQuery, setResultQuery] = useState("")
  const [collapsed, setCollapsed] = useState<string[]>([])
  const [reload, setReload] = useState(0)
  const options = { ...config?.settings, ...overrides }
  const isVector = !options.search_mode || options.search_mode === "vector"
  const { t } = useTranslation()
  const [draft, setDraft] = useState("")
  const [topK, setTopK] = useState("8")
  const [minScore, setMinScore] = useState("")
  const [response, setResponse] = useState<KnowledgeChunkSearchResponse | null>(null)
  const [showRaw, setShowRaw] = useState(false)
  const [preview, setPreview] = useState<KnowledgeChunkHit | null>(null)
  const [searchedLimit, setSearchedLimit] = useState(8)
  const [searchedQuery, setSearchedQuery] = useState("")
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState("")
  const [dialogFile, setDialogFile] = useState<{ id: string; name: string } | null>(null)

  useEffect(() => {
    let active = true
    setError("")
    Promise.all([getKnowledgeSettings(kbId), listKnowledgeFiles(kbId)]).then(([value, items]) => {
      if (!active) return
      setConfig(value)
      setFiles(items.filter(file => ["indexed", "extracting", "extracted"].includes(file.status)))
      setTopK(String(value.settings.top_k))
      setMinScore(value.settings.min_score === null ? "" : String(value.settings.min_score))
    }).catch((e: unknown) => { if (active) setError(e instanceof Error ? e.message : t("Failed to load settings")) })
    return () => { active = false }
  }, [kbId, reload, t])

  useEffect(() => {
    if (settingsVersion === 0) return
    let active = true
    getKnowledgeSettings(kbId).then((value) => {
      if (!active) return
      setConfig(value)
      setTopK(String(value.settings.top_k))
      setMinScore(value.settings.min_score === null ? "" : String(value.settings.min_score))
    }).catch(() => {
      // Retain existing settings and search results if background refresh fails.
    })
    return () => { active = false }
  }, [kbId, settingsVersion])

  const scopeTerm = scopeQuery.trim().toLocaleLowerCase()
  const scopeFiles = files.filter(file => file.original_file_name.toLocaleLowerCase().includes(scopeTerm))
  const groups = useMemo(() => {
    const term = resultQuery.trim().toLocaleLowerCase()
    const hits = response?.hits ?? []
    return groupChunksByFile(term ? hits.filter(hit =>
      [hit.file_name, hit.file_id, hit.chunk_id, hit.content].some(value => value?.toLocaleLowerCase().includes(term))
    ) : hits)
  }, [response, resultQuery])
  const expanded = groups.some(group => !collapsed.includes(group.key))

  function filterResults(value: string) {
    setResultQuery(value)
    setCollapsed([])
    setPreview(null)
  }

  async function runSearch(event?: React.FormEvent) {
    event?.preventDefault()
    const query = draft.trim()
    if (!query || loading || !config) return
    const limit = clampTopK(topK)
    setTopK(String(limit))
    setLoading(true)
    filterResults("")
    setResponse(null)
    setError("")
    try {
      const payload = { ...overrides }
      if (fileIds.length) payload.file_ids = fileIds
      if (isVector && !minScore && config.settings.min_score !== null) payload.min_score = null
      const threshold = isVector && minScore ? Number(minScore) : undefined
      const result = Object.keys(payload).length
        ? await searchKnowledgeChunks(kbId, query, limit, threshold, payload)
        : await searchKnowledgeChunks(kbId, query, limit, threshold)
      setResponse(result)
      setSearchedQuery(query)
      setSearchedLimit(limit)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("Request failed"))
    } finally {
      setLoading(false)
    }
  }

  function clearSearch() {
    filterResults("")
    setShowRaw(false)
    setResponse(null)
    setSearchedQuery("")
    setError("")
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border px-(--page-padding) py-3">
        <div className="flex items-center gap-2.5">
          <h2 className="text-sm font-medium">{t("Search chunks")}</h2>
          {response && (
            <Badge variant="secondary" className="rounded-md tabular-nums">
              {response.hits.length}
            </Badge>
          )}
        </div>
        {response && (
          <div className="flex items-center gap-1">
            <Button variant={showRaw ? "secondary" : "ghost"} size="sm" aria-pressed={showRaw}
              onClick={() => { setShowRaw(!showRaw); setPreview(null) }}>
              <Braces />{t("Raw JSON")}
            </Button>
            <Button variant="ghost" size="sm" onClick={clearSearch}>
              <X />{t("Clear results")}
            </Button>
          </div>
        )}
      </div>
      <div className="grid min-h-0 flex-1 grid-rows-[32%_minmax(0,1fr)] overflow-hidden lg:grid-cols-[minmax(260px,24%)_minmax(0,1fr)] lg:grid-rows-1">
        <form
          onSubmit={runSearch}
          className="flex min-h-0 flex-col gap-4 overflow-y-auto border-b border-border p-(--page-padding) lg:border-r lg:border-b-0"
        >
          <div>
            <h3 className="text-sm font-medium">{t("Search your collection")}</h3>
            <p className="mt-1 text-xs leading-5 text-muted-foreground">
              {t("Search across indexed chunks. Results are grouped by document.")}
            </p>
          </div>
          <div className="grid gap-2">
            <Label htmlFor="knowledge-search-query" className="text-xs font-medium">
              {t("Query")}
            </Label>
            <Textarea
              id="knowledge-search-query"
              value={draft}
              maxLength={2000}
              onChange={(event) => setDraft(event.target.value)}
              placeholder={t("Describe what you are looking for…")}
              rows={3}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  event.currentTarget.form?.requestSubmit()
                }
              }}
            />
          </div>
          <RetrievalControls value={options} capabilities={config?.capabilities}
            onChange={patch => setOverrides(current => ({ ...current, ...patch }))} />
          {files.length > 0 && <Collapsible className="text-xs">
            <CollapsibleTrigger className="flex w-full items-center justify-between font-medium">{t("Search scope")} · {fileIds.length ? t("{{count}} selected", { count: fileIds.length }) : t("All indexed documents")}<ChevronDown className="size-4" /></CollapsibleTrigger>
            <CollapsibleContent>
            <div className="mt-2 flex items-center gap-1">
              <Input className="h-8 min-w-0 text-xs" aria-label={t("Filter indexed documents")} placeholder={t("Filter indexed documents")}
                value={scopeQuery} onChange={event => setScopeQuery(event.target.value)}
                onKeyDown={event => { if (event.key === "Enter") event.preventDefault() }} />
              {fileIds.length > 0 && <Button type="button" size="icon-xs" variant="ghost" aria-label={t("Clear selection")}
                title={t("Clear selection")} onClick={() => setFileIds([])}><X /></Button>}
            </div>
            <div className="mt-3 grid max-h-40 gap-2 overflow-auto">
              {!scopeFiles.length && <p className="text-muted-foreground">{t("No matching documents")}</p>}
              {scopeFiles.map(file => <Label key={file.file_id} className="flex min-w-0 items-center gap-2 text-xs">
                <Checkbox checked={fileIds.includes(file.file_id)} onCheckedChange={checked =>
                  setFileIds(ids => checked ? [...ids, file.file_id] : ids.filter(id => id !== file.file_id))} />
                <span className="truncate" title={file.original_file_name}>{file.original_file_name}</span>
              </Label>)}
            </div>
          </CollapsibleContent></Collapsible>}
          <div className="grid grid-cols-2 gap-3">
            <div className="grid gap-2">
              <Label htmlFor="knowledge-search-topk" className="text-xs font-medium">
                {t("Top K")}
              </Label>
              <Input
                id="knowledge-search-topk"
                type="number"
                min={1}
                max={50}
                value={topK}
                onChange={(event) => setTopK(event.target.value)}
              />
            </div>
            {isVector && <div className="grid gap-2">
              <Label htmlFor="knowledge-search-minscore" className="text-xs font-medium">
                {t("Minimum similarity")}
              </Label>
              <Input
                id="knowledge-search-minscore"
                type="number"
                step="0.05"
                min={-1}
                max={1}
                value={minScore}
                placeholder="—"
                onChange={(event) => setMinScore(event.target.value)}
              />
            </div>}
          </div>
          <Label className="flex items-center gap-2 text-xs">
            <Checkbox checked={options.rerank ?? false} onCheckedChange={v => setOverrides(current => ({ ...current, rerank: v === true }))} />
            {t("Use platform rerank model")}
          </Label>
          <p className="text-[11px] leading-4 text-muted-foreground">{t("These options apply only to this test search. Knowledge Chat uses saved collection settings.")}</p>
          <Button type="submit" disabled={!config || !draft.trim() || loading || (options.search_mode === "hybrid" && options.vector_weight === 0 && options.bm25_weight === 0)}>
            {loading ? <Spinner /> : <Search />}
            {loading ? t("Searching…") : t("Search collection")}
          </Button>
          {response && (
            <dl className="grid gap-2 rounded-lg border border-border bg-muted/30 p-3 text-[11px] text-muted-foreground">
              <div className="flex items-center justify-between gap-3">
                <dt>{t("Retriever")}</dt>
                <dd className="text-right text-foreground">
                  {response.rerank?.applied
                    ? t("Reranked by {{model}}", { model: response.rerank.model_spec })
                    : response.hits[0]?.score_type === "hybrid" ? t("Hybrid search")
                    : response.hits[0]?.score_type === "bm25" ? "BM25"
                    : response.hits[0]?.score_type === "cosine" ? t("Cosine similarity") : "—"}
                </dd>
              </div>
              <div className="flex items-center justify-between gap-3">
                <dt>{t("Embedding")}</dt>
                <dd className="max-w-40 truncate text-right text-foreground" title={response.embedding_model_spec}>
                  {response.embedding_model_spec} · {response.embedding_dimension}d
                </dd>
              </div>
              <div className="flex items-center justify-between gap-3">
                <dt>{t("Candidates")}</dt>
                <dd className="text-right text-foreground tabular-nums">
                  {response.rerank ? response.rerank.candidate_count : response.hits.length}
                </dd>
              </div>
            </dl>
          )}
        </form>

        <div className="@container min-h-0 min-w-0">
          <div className={preview ? "grid h-full grid-rows-2 @2xl:grid-cols-2 @2xl:grid-rows-1" : "h-full"}>
            <section className="h-full min-h-0 min-w-0 overflow-y-auto p-(--page-padding)" aria-label={t("Search results")}>
              {loading ? (
                <div className="grid min-h-60 place-items-center text-muted-foreground" role="status" aria-label={t("Searching…")}>
                  <Spinner className="size-6" />
                </div>
              ) : error ? (
                <Empty className="min-h-60">
                  <EmptyMedia><Search /></EmptyMedia>
                  <EmptyTitle>{t("Search failed")}</EmptyTitle>
                  <EmptyDescription role="alert">{error}</EmptyDescription>
                  <Button variant="outline" onClick={() => config ? runSearch() : setReload(v => v + 1)}>{t("Retry")}</Button>
                </Empty>
              ) : !response ? (
                <Empty className="min-h-60">
                  <EmptyMedia><Sparkles /></EmptyMedia>
                  <EmptyTitle>{t("Search your collection")}</EmptyTitle>
                  <EmptyDescription>
                    {t("Enter a query to retrieve the most relevant indexed chunks.")}
                  </EmptyDescription>
                </Empty>
              ) : showRaw ? (
                <pre className="font-mono text-xs leading-5 whitespace-pre-wrap [overflow-wrap:anywhere]">
                  {JSON.stringify(response, null, 2)}
                </pre>
              ) : !response.hits.length ? (
                <Empty className="min-h-60">
                  <EmptyMedia><Search /></EmptyMedia>
                  <EmptyTitle>{t("No matching chunks")}</EmptyTitle>
                  <EmptyDescription>
                    {t("Try a different query or lower the minimum similarity.")}
                  </EmptyDescription>
                </Empty>
              ) : (
                <div className="grid gap-4">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
                    <span className="min-w-0 [overflow-wrap:anywhere]">
                      {t("{{chunks}} chunks from {{files}} files", {
                        chunks: groups.reduce((sum, group) => sum + group.chunks.length, 0),
                        files: groups.length
                      })}
                      {searchedQuery ? ` · “${searchedQuery}”` : ""}
                    </span>
                    <span className="tabular-nums">
                      {t("Top K")}: {searchedLimit}
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    <div className="relative min-w-0 flex-1">
                      <Input className="h-8 pr-8 text-xs" aria-label={t("Filter results by file or text")}
                        placeholder={t("Filter results by file or text")} value={resultQuery}
                        onChange={event => filterResults(event.target.value)} />
                      {resultQuery && <Button size="icon-xs" variant="ghost" className="absolute top-1 right-1"
                        aria-label={t("Clear filters")} onClick={() => filterResults("")}><X /></Button>}
                    </div>
                    {!!groups.length && (
                      <Button variant="ghost" size="sm" onClick={() => setCollapsed(expanded ? groups.map(group => group.key) : [])}>
                        {expanded ? t("Collapse all") : t("Expand all")}
                      </Button>
                    )}
                  </div>
                  {!groups.length && <p role="status" className="py-8 text-center text-xs text-muted-foreground">{t("No matching chunks")}</p>}
                  {groups.map((group) => (
                    <Collapsible key={group.key} className="overflow-hidden rounded-xl border border-border bg-card/50"
                      open={!collapsed.includes(group.key)}
                      onOpenChange={open => setCollapsed(current => open
                        ? current.filter(key => key !== group.key) : [...current, group.key])}>
                      <header className="flex flex-wrap items-center justify-between gap-2 bg-muted/35 px-3 py-2.5">
                        <CollapsibleTrigger className="flex min-w-0 flex-1 items-center gap-2 text-left"
                          aria-label={t("Matches in {{file}}", { file: group.fileName })}>
                          <ChevronDown className={collapsed.includes(group.key) ? "size-3.5 shrink-0 -rotate-90" : "size-3.5 shrink-0"} />
                          <FileTypeIcon name={group.fileName} className="size-4" />
                          <span className="truncate text-xs font-medium" title={group.fileName}>
                            {group.fileName}
                          </span>
                          <Badge variant="outline" className="rounded-md text-[10px] font-normal">
                            {t("{{count}} chunks", { count: group.chunks.length })}
                          </Badge>
                        </CollapsibleTrigger>
                        <div className="flex items-center gap-1">
                          <Button variant="ghost" size="icon-xs"
                            aria-label={t("Open source for {{file}}", { file: group.fileName })}
                            title={t("Open source for {{file}}", { file: group.fileName })}
                            onClick={() => setPreview(group.chunks[0] ?? null)}>
                            <Eye />
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => setDialogFile({ id: group.fileId, name: group.fileName })}
                          >
                            {t("View all chunks")}
                          </Button>
                        </div>
                      </header>
                      <CollapsibleContent className="grid gap-2.5 border-t border-border p-3">
                        {group.chunks.map((chunk, index) => (
                          <ChunkCard key={chunk.chunk_id || `${group.key}-${index}`}
                            chunk={chunk} position={response.hits.indexOf(chunk) + 1} selected={preview === chunk}
                            onPreview={() => setPreview(preview === chunk ? null : chunk)} />
                        ))}
                      </CollapsibleContent>
                    </Collapsible>
                  ))}
                </div>
              )}
            </section>
            {preview && (
              <aside aria-label={t("Matched document")} className="flex min-h-0 min-w-0 flex-col border-t @2xl:border-t-0 @2xl:border-l">
                <header className="flex items-center justify-between border-b px-4 py-2">
                  <span className="text-xs font-medium">{t("Matched document")} · {t("Chunk")} {preview.chunk_index + 1}</span>
                  <Button variant="ghost" size="icon-xs" aria-label={t("Close preview")} onClick={() => setPreview(null)}><X /></Button>
                </header>
                <DocumentReader key={JSON.stringify([preview.file_id, preview.chunk_id])}
                  kbId={kbId} fileId={preview.file_id} source={preview.source} />
              </aside>
            )}
          </div>
        </div>
      </div>
      <FileChunksDialog
        kbId={kbId}
        fileId={dialogFile?.id ?? null}
        fileName={dialogFile?.name}
        open={dialogFile !== null}
        onOpenChange={(open) => { if (!open) setDialogFile(null) }}
      />
    </div>
  )
}
