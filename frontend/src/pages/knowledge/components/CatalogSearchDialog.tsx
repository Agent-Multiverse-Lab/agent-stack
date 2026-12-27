import { useEffect, useRef, useState } from "react"
import { ArrowLeft, Search } from "lucide-react"

import type { CatalogBase } from "@/api/knowledge-catalog"
import { readCatalogSource, searchCatalogBase, type CatalogHit, type CatalogSearchMode } from "@/api/knowledge-catalog-search"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"

interface Group {
  base: CatalogBase
  files: CatalogHit[]
  more?: boolean
  error?: string
}

interface Source {
  base: CatalogBase
  hit: CatalogHit
}

function CatalogSource({ source: { base, hit }, onBack }: { source: Source; onBack: () => void }) {
  const { t } = useTranslation()
  const [offset, setOffset] = useState(Math.max(0, (hit.start_line ?? 1) - 1))
  const [page, setPage] = useState<Awaited<ReturnType<typeof readCatalogSource>>>()
  const [error, setError] = useState("")
  useEffect(() => {
    const controller = new AbortController()
    setPage(undefined)
    setError("")
    readCatalogSource(base.kb_id, hit, offset, controller.signal).then(result => {
      if (!controller.signal.aborted) setPage(result)
    }).catch((caught: unknown) => {
      if (!controller.signal.aborted) setError(caught instanceof Error ? caught.message : t("Request failed"))
    })
    return () => controller.abort()
  }, [base.kb_id, hit, offset, t])

  const next = page?.next_offset
  return (
    <div className="grid min-w-0 gap-3">
      <Button variant="ghost" size="sm" className="justify-self-start" onClick={onBack}><ArrowLeft />{t("Back to search results")}</Button>
      <h3 className="break-all font-medium">{base.name} / {hit.filename}</h3>
      {error ? <p role="alert" className="text-destructive">{error}</p> : page ?
        <pre key={offset} className="max-h-[45vh] overflow-auto rounded-lg bg-muted p-3 text-xs whitespace-pre-wrap break-words">{page.content || t("Empty document")}</pre> : <Spinner />}
      <div className="flex gap-2">
        {offset > 0 && <Button size="sm" variant="outline" onClick={() => setOffset(0)}>{t("Read from the beginning")}</Button>}
        {next != null && <Button size="sm" variant="outline" onClick={() => setOffset(next)}>{t("Read next lines")}</Button>}
      </div>
    </div>
  )
}

export function CatalogSearchDialog({ bases, onClose }: { bases: CatalogBase[]; onClose: () => void }) {
  const { t } = useTranslation()
  const local = bases.filter(base => base.supports_documents)
  const [mode, setMode] = useState<CatalogSearchMode>(local.length ? "filename" : "content")
  const [selected, setSelected] = useState(() => (bases.length === 1 ? bases : local).map(base => base.kb_id))
  const [query, setQuery] = useState("")
  const [groups, setGroups] = useState<Group[]>([])
  const [loading, setLoading] = useState(false)
  const [source, setSource] = useState<Source>()
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])

  const targets = (mode === "filename" ? local : bases).filter(base => selected.includes(base.kb_id))

  function reset() {
    request.current?.abort()
    setGroups([])
    setLoading(false)
  }

  async function search(previous?: Group) {
    if (!query.trim() || !targets.length || loading) return
    if (!previous) setGroups([])
    const controller = new AbortController()
    request.current = controller
    setLoading(true)
    // 逐库鉴权，一个库查询失败时仍保留其他库的结果。
    for (const base of previous ? [previous.base] : targets) {
      const files = previous?.files ?? []
      let group: Group
      try {
        const result = await searchCatalogBase(base, mode, query.trim(), controller.signal, files.length)
        group = { base, files: [...files, ...result.files], more: result.has_more }
      } catch (caught) {
        group = { base, files, more: previous?.more, error: caught instanceof Error ? caught.message : t("Request failed") }
      }
      if (controller.signal.aborted) return
      setGroups(current => previous ? current.map(item => item === previous ? group : item) : [...current, group])
    }
    setLoading(false)
  }

  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t("Search across collections")}</DialogTitle>
          <DialogDescription>{t("Choose collections to search. Content queries also go to the selected external sources.")}</DialogDescription>
        </DialogHeader>
        {source ? <CatalogSource source={source} onBack={() => setSource(undefined)} /> : (
          <>
            <div className="flex gap-1">
              {(["filename", "content"] as const).map(key => (
                <Button key={key} size="sm" variant={mode === key ? "secondary" : "ghost"} aria-pressed={mode === key}
                  disabled={key === "filename" && !local.length} onClick={() => { reset(); setMode(key) }}>
                  {key === "filename" ? t("File name") : t("Content")}
                </Button>
              ))}
            </div>
            <div className="grid max-h-32 gap-2 overflow-auto p-1 sm:grid-cols-2">
              {bases.map(base => {
                const disabled = mode === "filename" && !base.supports_documents
                return (
                  <Label key={base.kb_id} className={disabled ? "text-muted-foreground" : ""}>
                    <Checkbox disabled={disabled} checked={!disabled && selected.includes(base.kb_id)}
                      onCheckedChange={checked => {
                        reset()
                        setSelected(current => checked ? [...current, base.kb_id] : current.filter(id => id !== base.kb_id))
                      }} />
                    <span className="truncate" title={base.kb_id}>{base.name}</span>
                    <span className="text-xs text-muted-foreground">{base.kb_type}</span>
                  </Label>
                )
              })}
            </div>
            {!targets.length && <p className="text-muted-foreground">{t("Select a collection to search.")}</p>}
            <form className="flex gap-2" onSubmit={event => { event.preventDefault(); void search() }}>
              <Input autoFocus maxLength={2000} aria-label={t("Search selected collections")} placeholder={t("Search selected collections")}
                value={query} onChange={event => { reset(); setQuery(event.target.value) }} />
              <Button type="submit" disabled={loading || !query.trim() || !targets.length}>{loading ? <Spinner /> : <Search />}{t("Search")}</Button>
            </form>
            <div aria-live="polite" className="grid min-w-0 gap-4">
              {groups.map(group => (
                <section key={group.base.kb_id} className="grid min-w-0 gap-2">
                  <h3 className="break-all font-medium">{group.base.name} · {group.files.length}</h3>
                  {group.error ? <p role="alert" className="text-destructive">{group.error}</p> :
                    !group.files.length && <p className="text-muted-foreground">{t("No matches in this collection")}</p>}
                  {group.files.map((hit, index) => (
                    <article key={index} className="grid min-w-0 gap-1 rounded-lg bg-muted p-3">
                      <div className="flex items-center justify-between gap-2">
                        <span className="break-all font-medium">{hit.filename}</span>
                        {hit.status && <span className="text-xs text-muted-foreground">{t(hit.status)}</span>}
                        {group.base.supports_document_read && hit.file_id && !["uploaded", "parsing"].includes(hit.status ?? "") &&
                          <Button size="sm" variant="outline" onClick={() => setSource({ base: group.base, hit })}>{t("Open source")}</Button>}
                      </div>
                      {hit.content && hit.content !== hit.filename && <p className="whitespace-pre-wrap break-words text-muted-foreground">{hit.content}</p>}
                    </article>
                  ))}
                  {group.more && <Button size="sm" variant="outline" disabled={loading} onClick={() => void search(group)}>{t("Load more")}</Button>}
                </section>
              ))}
            </div>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}
