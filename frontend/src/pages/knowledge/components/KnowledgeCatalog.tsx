import { useEffect, useState } from "react"
import { Link } from "react-router"
import { BookOpen, ChartNoAxesCombined, Copy, Files, FolderInput, Pencil, Plus, RefreshCw, ScanText, Search, Trash2 } from "lucide-react"
import { toast } from "sonner"

import type { KnowledgeBase } from "@/api/knowledge"
import { deleteCatalogBase, loadCatalogTypes, loadKnowledgeCatalog } from "@/api/knowledge-catalog"
import type { CatalogBase, CatalogTypes } from "@/api/knowledge-catalog"
import { Badge } from "@/components/ui/badge"
import { Button, buttonVariants } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { formatDateTime, formatFileSize } from "@/pages/knowledge/lib/format"
import { CatalogDocumentsDialog } from "./CatalogDocumentsDialog"
import { CatalogImportDialog } from "./CatalogImportDialog"
import { CatalogOcrDialog } from "./CatalogOcrDialog"
import { CatalogSearchDialog } from "./CatalogSearchDialog"
import { KnowledgeMcpButton } from "./KnowledgeMcpDialog"
import { ManagedBaseDialog } from "./ManagedBaseDialog"

type Action =
  | { kind: "ocr" }
  | { kind: "edit"; base?: CatalogBase }
  | { kind: "delete" | "import" | "documents"; base: CatalogBase }
  | { kind: "search"; bases: CatalogBase[] }

function DeleteCatalogBase({ base, onClose, onDeleted }: {
  base: CatalogBase
  onClose: () => void
  onDeleted: () => void
}) {
  const { t } = useTranslation()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  async function remove() {
    if (busy || !base.can_manage) return
    setBusy(true)
    setError("")
    try {
      await deleteCatalogBase(base.kb_id)
      toast.success(t("Knowledge base deleted"))
      onDeleted()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("Request failed"))
      setBusy(false)
    }
  }
  return (
    <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
      <DialogContent showCloseButton={!busy}>
        <DialogHeader>
          <DialogTitle>{t("Delete this knowledge base?")}</DialogTitle>
          <DialogDescription className="break-all">{base.supports_documents
            ? t("This will permanently delete {{name}} and all of its files.", { name: base.name })
            : t("Remove the connection to {{name}}? The original documents will be kept.", { name: base.name })}</DialogDescription>
        </DialogHeader>
        <code className="break-all text-xs text-muted-foreground">{base.kb_id}</code>
        {error && <p role="alert" className="text-destructive">{error}</p>}
        <DialogFooter>
          <Button variant="outline" disabled={busy} onClick={onClose}>{t("Cancel")}</Button>
          <Button variant="destructive" disabled={busy} onClick={remove}>{busy && <Spinner />}{t("Delete")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export function KnowledgeCatalog({ personal }: { personal: KnowledgeBase[] }) {
  const { t } = useTranslation()
  const [catalog, setCatalog] = useState<Awaited<ReturnType<typeof loadKnowledgeCatalog>>>()
  const [types, setTypes] = useState<CatalogTypes>({})
  const [error, setError] = useState("")
  const [typeError, setTypeError] = useState("")
  const [reload, setReload] = useState(0)
  const [query, setQuery] = useState("")
  const [kind, setKind] = useState("all")
  const [action, setAction] = useState<Action>()

  useEffect(() => {
    let active = true
    setCatalog(undefined)
    setTypes({})
    setError("")
    setTypeError("")
    loadKnowledgeCatalog().then(async result => {
      if (!active) return
      setCatalog(result)
      if (result.admin) {
        try {
          const available = await loadCatalogTypes()
          if (active) setTypes(available)
        } catch (caught) {
          if (active) setTypeError(caught instanceof Error ? caught.message : t("Request failed"))
        }
      }
    }).catch((caught: unknown) => {
      if (active) setError(caught instanceof Error ? caught.message : t("Request failed"))
    })
    return () => { active = false }
  }, [reload, t])

  function close() { setAction(undefined) }
  function refresh() { close(); setReload(value => value + 1) }

  async function copyId(id: string) {
    try {
      await navigator.clipboard.writeText(id)
      toast.success(t("Collection ID copied"))
    } catch {
      toast.error(t("Unable to copy collection ID"))
    }
  }

  if (error) return (
    <Empty className="min-h-72">
      <EmptyTitle>{t("Unable to load knowledge bases")}</EmptyTitle>
      <EmptyDescription role="alert">{error}</EmptyDescription>
      <Button variant="outline" onClick={refresh}>{t("Retry")}</Button>
    </Empty>
  )
  if (!catalog) return <div className="grid min-h-72 place-items-center" role="status" aria-label={t("Loading knowledge bases")}><Spinner /></div>

  const personalIds = new Set(personal.map(base => base.kb_id))
  const bases = catalog.bases.filter(base => !personalIds.has(base.kb_id))
  const kinds = [...new Set(bases.map(base => base.kb_type))]
  const keyword = query.trim().toLocaleLowerCase()
  const visible = bases.filter(base => (kind === "all" || kind === base.kb_type) &&
    [base.name, base.description, base.kb_id].some(value => value.toLocaleLowerCase().includes(keyword)))
  const typeName = (type: string) => types[type]?.name ?? ({ milvus: "Milvus", feishu: t("Feishu"), notion: "Notion", dify: "Dify" }[type] || type)
  const sharing = { global: t("Everyone"), department: t("Specific departments"), user: t("Specific users") }

  return (
    <>
      <header className="flex min-h-12 flex-wrap items-center justify-between gap-2 border-b border-border bg-card px-(--page-padding) py-1.5">
        <div className="flex flex-wrap items-center gap-2">
          <Input value={query} className="h-8 w-52" placeholder={t("Search knowledge bases")} aria-label={t("Search knowledge bases")} onChange={event => setQuery(event.target.value)} />
          <Select value={kind} onValueChange={value => setKind(value ?? "all")}>
            <SelectTrigger aria-label={t("Knowledge source")}><SelectValue>{kind === "all" ? t("All types") : typeName(kind)}</SelectValue></SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{t("All types")}</SelectItem>
              {kinds.map(type => <SelectItem key={type} value={type}>{typeName(type)}</SelectItem>)}
            </SelectContent>
          </Select>
          <Button variant="ghost" size="icon" aria-label={t("Refresh")} onClick={refresh}><RefreshCw /></Button>
        </div>
        {catalog.admin && <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" aria-haspopup="dialog" onClick={() => setAction({ kind: "ocr" })}><ScanText />{t("OCR engines")}</Button>
          <Button variant="outline" disabled={!bases.length} onClick={() => setAction({ kind: "search", bases })}><Search />{t("Search across collections")}</Button>
          <Button disabled={!Object.keys(types).length} onClick={() => setAction({ kind: "edit" })}><Plus />{t("Create managed knowledge base")}</Button>
        </div>}
      </header>
      <div className="grid gap-3 p-(--page-padding)">
        {typeError && <div role="alert" className="text-sm text-destructive">{typeError} <Button variant="ghost" size="sm" onClick={refresh}>{t("Retry")}</Button></div>}
        {!catalog.admin && <p className="text-xs text-muted-foreground">{t("Your access allows browsing collection names and descriptions.")}</p>}
        {!visible.length ? (
          <Empty className="min-h-60">
            <EmptyMedia variant="icon"><BookOpen /></EmptyMedia>
            <EmptyTitle>{bases.length ? t("No matching knowledge bases") : t("No shared collections yet")}</EmptyTitle>
            {bases.length > 0 && <Button variant="outline" onClick={() => { setKind("all"); setQuery("") }}>{t("Clear search")}</Button>}
          </Empty>
        ) : (
          <ul className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(min(100%,320px),1fr))]">
            {visible.map(base => {
              const manage = catalog.admin && base.can_manage === true
              const stats = base.supports_documents && base.stats
              return (
                <li key={base.kb_id} className="flex min-w-0 flex-col gap-3 rounded-xl border border-border bg-card p-4">
                  <div className="flex items-center gap-2">
                    <BookOpen className="size-4 shrink-0 text-muted-foreground" />
                    <h3 className="min-w-0 flex-1 truncate text-sm font-medium" title={base.name}>{base.name}</h3>
                    <Button variant="ghost" size="icon-sm" aria-label={t("Copy ID")} title={base.kb_id} onClick={() => copyId(base.kb_id)}><Copy /></Button>
                    {manage && <>
                      <KnowledgeMcpButton kbId={base.kb_id} name={base.name} />
                      <Button variant="ghost" size="icon-sm" aria-label={t("Edit knowledge base")} title={t("Edit knowledge base")} onClick={() => setAction({ kind: "edit", base })}><Pencil /></Button>
                      <Button variant="ghost" size="icon-sm" className="text-destructive" aria-label={t("Delete knowledge base")} title={t("Delete knowledge base")} onClick={() => setAction({ kind: "delete", base })}><Trash2 /></Button>
                    </>}
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    <Badge variant="outline">{typeName(base.kb_type)}</Badge>
                    <Badge variant="secondary">{manage ? t("Can manage") : t("Read only")}</Badge>
                    {manage && <Badge>{base.share_config?.read_scope ? sharing[base.share_config.read_scope.access_level] : t("Private")}</Badge>}
                  </div>
                  {base.description && <p className="whitespace-pre-wrap break-words text-sm text-muted-foreground">{base.description}</p>}
                  <div className="mt-auto grid gap-1 break-all text-xs text-muted-foreground">
                    <span>{t("Created by {{id}}", { id: base.created_by })}{base.created_at && " · " + formatDateTime(base.created_at)}</span>
                    {base.embedding_model_spec && <span>{base.embedding_model_spec}</span>}
                    {stats && <span>{t("{{count}} files", { count: stats.file_count })} · {t("{{count}} chunks", { count: stats.chunk_count })} · {formatFileSize(stats.total_size)}</span>}
                  </div>
                  {catalog.admin && <div className="flex flex-wrap items-center gap-1 border-t border-border pt-3">
                    <Button variant="ghost" size="sm" onClick={() => setAction({ kind: "search", bases: [base] })}><Search />{t("Search")}</Button>
                    {base.supports_documents && <Button variant="ghost" size="sm" onClick={() => setAction({ kind: "documents", base })}><Files />{t("Files")}</Button>}
                    <Link className={buttonVariants({ variant: "ghost", size: "sm" })}
                      to={`/knowledge/${encodeURIComponent(base.kb_id)}?tab=evaluation`}>
                      <ChartNoAxesCombined />{t("Evaluation")}
                    </Link>
                    {manage && base.supports_documents && base.kb_type === "milvus" && <Button variant="ghost" size="sm" onClick={() => setAction({ kind: "import", base })}><FolderInput />{t("Import")}</Button>}
                  </div>}
                </li>
              )
            })}
          </ul>
        )}
      </div>
      {action?.kind === "edit" && <ManagedBaseDialog base={action.base} types={types} onClose={close} onSaved={refresh} />}
      {action?.kind === "delete" && <DeleteCatalogBase base={action.base} onClose={close} onDeleted={refresh} />}
      {catalog.admin && action?.kind === "ocr" && <CatalogOcrDialog onClose={close} />}
      {catalog.admin && action?.kind === "import" && <CatalogImportDialog base={action.base} onClose={close} onImported={refresh} />}
      {action?.kind === "documents" && <CatalogDocumentsDialog base={action.base} onClose={refresh} />}
      {action?.kind === "search" && <CatalogSearchDialog bases={action.bases} onClose={close} />}
    </>
  )
}
