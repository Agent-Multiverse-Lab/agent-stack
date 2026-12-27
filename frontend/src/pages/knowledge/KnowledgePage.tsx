import folderIcon from "@/assets/folder.svg";
import { useEffect, useRef, useState } from "react"
import { Link, useNavigate } from "react-router"
import { ArrowDownAZ, ArrowUpRight, BookOpen, LayoutGrid, List, Plus, Search, X } from "lucide-react"
import { toast } from "sonner"

import { listModels } from "@/api/model"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { createKnowledgeBase, listKnowledgeBases } from "@/api/knowledge"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Spinner } from "@/components/ui/spinner"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { KnowledgeCatalog } from "@/pages/knowledge/components/KnowledgeCatalog"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import type { KnowledgeBase } from "@/api/knowledge"

export default function KnowledgePage() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [bases, setBases] = useState<KnowledgeBase[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [reload, setReload] = useState(0)
  const [query, setQuery] = useState("")
  const [view, setView] = useState<"grid" | "list">("grid")
  const [sortByName, setSortByName] = useState(false)
  const [createOpen, setCreateOpen] = useState(false)
  const [name, setName] = useState("")
  const [description, setDescription] = useState("")
  const [creating, setCreating] = useState(false)
  const mutationRef = useRef(false)
  const [catalog, setCatalog] = useState<string[]>([])
  const [model, setModel] = useState("")
  const [modelError, setModelError] = useState("")
  const [modelReload, setModelReload] = useState(0)

  useEffect(() => {
    if (!createOpen) return
    let active = true
    setCatalog([])
    setModel("")
    setModelError("")
    listModels("embedding").then(providers => {
      if (!active) return
      const specs = Object.values(providers).flatMap(provider =>
        provider.models.map(item => provider.provider_id + ":" + item.model_id))
      setCatalog(specs)
      if (specs.length === 1) setModel(specs[0]!)
      if (!specs.length) setModelError(t("Please enable an embedding model in model settings first."))
    }).catch((caught: unknown) => {
      if (active) setModelError(caught instanceof Error ? caught.message : t("Request failed"))
    })
    return () => { active = false }
  }, [createOpen, modelReload, t])

  useEffect(() => {
    let active = true
    setLoading(true)
    setError("")
    listKnowledgeBases()
      .then((items) => { if (active) setBases(items.filter(item => !item.is_managed)) })
      .catch((caught: unknown) => {
        if (active) setError(caught instanceof Error ? caught.message : t("Request failed"))
      })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [t, reload])

  async function handleCreate(event: React.FormEvent) {
    event.preventDefault()
    if (!name.trim() || !model || mutationRef.current) return
    mutationRef.current = true
    setCreating(true)
    try {
      const base = await createKnowledgeBase({ name: name.trim(), description: description.trim(), embedding_model_spec: model })
      setCreateOpen(false)
      setName("")
      setDescription("")
      navigate(`/knowledge/${base.kb_id}`)
    } catch (caught) {
      toast.error(caught instanceof Error ? caught.message : t("Request failed"))
    } finally {
      mutationRef.current = false
      setCreating(false)
    }
  }

  const search = query.trim().toLocaleLowerCase()
  const visibleBases = bases.filter((base) => `${base.name} ${base.description}`.toLocaleLowerCase().includes(search))
  if (sortByName) visibleBases.sort((a, b) => a.name.localeCompare(b.name))

  const personalView = (
    <TabsContent value="personal" className="flex min-h-0 flex-col">
      <header className="flex min-h-12 shrink-0 flex-wrap items-center justify-between gap-4 border-b border-border bg-card px-(--page-padding) py-1.5">
        <div className="flex items-center gap-2.5">
          <h1 className="text-sm font-medium">{t("All collections")}</h1>
          {!loading && !error && <Badge variant="secondary" className="rounded-md tabular-nums">{bases.length}</Badge>}
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <Button type="button" className="h-8 gap-2" onClick={() => setCreateOpen(true)}>
            <Plus className="size-4" />{t("Create knowledge base")}
          </Button>
          <div role="search" className="relative w-56 max-w-full">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input value={query} onChange={(event) => setQuery(event.target.value)} placeholder={t("Search knowledge bases")} aria-label={t("Search knowledge bases")} className="h-8 pl-9 pr-8" />
            {query && <Button variant="ghost" size="icon-xs" aria-label={t("Clear search")} className="absolute right-1.5 top-1/2 -translate-y-1/2" onClick={() => setQuery("")}><X /></Button>}
          </div>
          <Button variant={sortByName ? "secondary" : "ghost"} size="icon" aria-label={t("Sort by name")} title={t("Sort by name")} aria-pressed={sortByName} onClick={() => setSortByName((value) => !value)}><ArrowDownAZ /></Button>
          <div className="flex items-center gap-0.5 border-l border-border pl-2" role="group" aria-label={t("Collection view")}>
            <Button variant={view === "grid" ? "secondary" : "ghost"} size="icon" aria-label={t("Grid view")} title={t("Grid view")} aria-pressed={view === "grid"} onClick={() => setView("grid")}><LayoutGrid /></Button>
            <Button variant={view === "list" ? "secondary" : "ghost"} size="icon" aria-label={t("List view")} title={t("List view")} aria-pressed={view === "list"} onClick={() => setView("list")}><List /></Button>
          </div>
        </div>
      </header>

      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto p-(--page-padding)">

        {loading ? (
          <div className="grid min-h-72 place-items-center text-muted-foreground" role="status" aria-label={t("Loading knowledge bases")}><Spinner className="size-6" /></div>
        ) : error ? (
          <Empty className="min-h-72"><EmptyMedia><BookOpen /></EmptyMedia><EmptyTitle>{t("Unable to load knowledge bases")}</EmptyTitle><EmptyDescription role="alert">{error}</EmptyDescription><Button variant="outline" onClick={() => setReload((value) => value + 1)}>{t("Retry")}</Button></Empty>
        ) : visibleBases.length ? (
          <ul className={view === "grid" ? "grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(min(100%,210px),1fr))]" : "grid gap-2"}>
            {visibleBases.map((base) => {
              return (
                <li key={base.kb_id} className="min-w-0 rounded-xl border border-border bg-card">
                  <Link to={`/knowledge/${base.kb_id}`} className={`block rounded-xl outline-none transition-colors duration-(--hover-transition-duration) ease-in-out hover:bg-accent/40 focus-visible:bg-accent ${view === "grid" ? "p-3" : "flex min-h-24 items-center gap-5 p-4"}`}>
                    <div aria-hidden="true" className={view === "grid" ? "relative mb-3 flex h-20 items-center justify-center overflow-hidden rounded-lg bg-muted/55" : "grid size-14 shrink-0 place-items-center rounded-lg bg-muted"}>
                      <img src={folderIcon} alt="" className="size-6 shrink-0" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <h3 className="truncate text-sm font-medium tracking-tight">{base.name}</h3>
                        {view === "grid" && <ArrowUpRight aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />}
                      </div>
                      {base.description && <p className={`mt-1 text-[13px] leading-5 text-muted-foreground ${view === "grid" ? "line-clamp-2 min-h-10" : "truncate"}`}>{base.description}</p>}
                      {view === "grid" && !base.description && <div className="h-10" />}
                      <div className={`flex flex-wrap items-center gap-1.5 ${view === "grid" ? "mt-3 border-t border-border pt-2.5" : "mt-2"}`}>
                        <Badge variant="outline" className="rounded-md text-[10px] font-normal">{t("Vector collection")}</Badge>
                        <Badge variant={base.status === "active" ? "success" : "outline"} className="rounded-md text-[10px] font-normal">{t(base.status)}</Badge>
                      </div>
                    </div>
                    {view === "list" && <ArrowUpRight className="size-4 shrink-0 text-muted-foreground" />}
                  </Link>
                </li>
              )
            })}
          </ul>
        ) : (
          <Empty className="min-h-80">
            <EmptyMedia className="mb-2 grid size-16 place-items-center rounded-2xl bg-muted text-primary">{search ? <Search className="size-7" /> : <BookOpen className="size-7" strokeWidth={1.4} />}</EmptyMedia>
            <EmptyTitle>{search ? t("No matching knowledge bases") : t("No knowledge bases yet")}</EmptyTitle>
            {search && <EmptyDescription>{t("Try a different name or keyword.")}</EmptyDescription>}
            <Button variant="outline" onClick={() => search ? setQuery("") : setCreateOpen(true)}>{search ? t("Clear search") : t("Create your first collection")}</Button>
          </Empty>
        )}
        {!loading && !error && <footer className="mt-auto flex items-center justify-between gap-4 pt-12 text-[11px] text-muted-foreground"><span>{t("{{count}} collections", { count: bases.length })}</span><span className="flex items-center gap-1.5"><BookOpen className="size-3" />{t("Your knowledge, connected")}</span></footer>}
      </div>
    </TabsContent>
  )

  return (
    <div role="region" aria-label={t("Knowledge Bases")} className="flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden bg-background text-foreground">
      <Tabs defaultValue="personal" className="min-h-0 flex-1">
        <TabsList className="min-h-11 w-full shrink-0 justify-start gap-6 border-b border-border bg-card px-(--page-padding)" aria-label={t("Knowledge base navigation")}>
          <TabsTrigger className="h-11 border-b-2 border-transparent data-active:border-primary" value="personal">{t("Personal collections")}</TabsTrigger>
          <TabsTrigger className="h-11 border-b-2 border-transparent data-active:border-primary" value="shared">{t("Shared and managed")}</TabsTrigger>
        </TabsList>
        {personalView}
        <TabsContent value="shared" className="min-h-0 overflow-auto">
          {loading ? <Spinner className="m-6" /> : error ? (
            <Empty><EmptyDescription role="alert">{error}</EmptyDescription><Button variant="outline" onClick={() => setReload(n => n + 1)}>{t("Retry")}</Button></Empty>
          ) : <KnowledgeCatalog personal={bases} />}
        </TabsContent>
      </Tabs>
      <Dialog open={createOpen} onOpenChange={(open) => { if (!creating) setCreateOpen(open) }}>
        <DialogContent>
          <form onSubmit={handleCreate}>
            <DialogHeader><DialogTitle>{t("Create knowledge base")}</DialogTitle><DialogDescription className="sr-only">{t("Create knowledge base")}</DialogDescription></DialogHeader>
            <div className="grid gap-4 py-5">
              <div className="flex items-center justify-between rounded-lg bg-muted px-3 py-2 text-xs">
                <span className="flex items-center gap-2 font-medium"><BookOpen className="size-4" />{t("Local vector collection")}</span>
                <span className="text-muted-foreground">{t("Private to you")}</span>
              </div>
              <div className="grid gap-2"><Label htmlFor="knowledge-name">{t("Knowledge base name")}</Label><Input id="knowledge-name" maxLength={255} value={name} onChange={(event) => setName(event.target.value)} placeholder={t("Knowledge base name")} autoFocus disabled={creating} /></div>
              <div className="grid gap-2"><Label htmlFor="knowledge-description">{t("Description (optional)")}</Label><Textarea id="knowledge-description" value={description} onChange={(event) => setDescription(event.target.value)} rows={3} disabled={creating} /></div>
              <div className="grid gap-2">
                <Label htmlFor="knowledge-model">{t("Embedding model")}</Label>
                <Select value={model || null} onValueChange={value => setModel(value ?? "")} disabled={creating || !catalog.length}>
                  <SelectTrigger id="knowledge-model" className="w-full"><SelectValue placeholder={t("Select an enabled model")} /></SelectTrigger>
                  <SelectContent>{catalog.map(spec => <SelectItem key={spec} value={spec}>{spec}</SelectItem>)}</SelectContent>
                </Select>
                {modelError && <p role="alert" className="text-xs text-destructive">{modelError}
                  <Button type="button" size="sm" variant="ghost" onClick={() => setModelReload(n => n + 1)}>{t("Retry")}</Button>
                </p>}
                <p className="text-xs leading-5 text-muted-foreground">{t("Locked after creation. Dimensions are validated on first index; documents default to level-3 heading chunks (~512 tokens each).")}</p>
              </div>
            </div>
            <DialogFooter><Button variant="ghost" type="button" disabled={creating} onClick={() => setCreateOpen(false)}>{t("Cancel")}</Button><Button type="submit" disabled={!name.trim() || !model || creating}>{creating && <Spinner />}{t("Create knowledge base")}</Button></DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  )
}
