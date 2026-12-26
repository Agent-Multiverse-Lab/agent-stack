import { RetrievalControls } from "./RetrievalControls"
import { Label } from "@/components/ui/label"
import { useEffect, useState } from "react"
import { toast } from "sonner"
import { deleteKnowledgeBase, getKnowledgeSettings, saveKnowledgeSettings } from "@/api/knowledge"
import type { KnowledgeConfiguration, KnowledgeSettings } from "@/api/knowledge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"

export function KnowledgeSettingsDialog({
  kbId,
  open,
  onOpenChange,
  onSaved,
  onDeleted
}: {
  kbId: string
  open: boolean
  onOpenChange: (open: boolean) => void
  onSaved: (updated?: KnowledgeConfiguration) => void
  onDeleted?: () => void
}) {
  const { t } = useTranslation()
  const [value, setValue] = useState<KnowledgeConfiguration | null>(null)
  const [loadedName, setLoadedName] = useState("")
  const [error, setError] = useState("")
  const [reload, setReload] = useState(0)
  const [saving, setSaving] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [deleteError, setDeleteError] = useState("")
  useEffect(() => {
    if (!open) {
      setConfirmDelete(false)
      setDeleteError("")
      return
    }
    let active = true
    setValue(null); setLoadedName(""); setError(""); setConfirmDelete(false); setDeleteError("")
    getKnowledgeSettings(kbId)
      .then(data => { if (active) { setValue(data); setLoadedName(data.name) } })
      .catch((e: unknown) => { if (active) setError(e instanceof Error ? e.message : t("Failed to load settings")) })
    return () => { active = false }
  }, [kbId, open, reload, t])
  function change<K extends keyof KnowledgeSettings>(key: K, next: KnowledgeSettings[K]) {
    setValue(current => current ? { ...current, settings: { ...current.settings, [key]: next } } : current)
  }
  const trimmedName = value?.name.trim() ?? ""
  const nameError = value
    ? !trimmedName
      ? t("Name is required.")
      : /[/\\]/.test(trimmedName)
        ? t("Name cannot contain / or \\.")
        : ""
    : ""
  const hybridZeroWeights = Boolean(
    value &&
    value.settings.search_mode === "hybrid" &&
    (value.settings.vector_weight ?? 0.7) === 0 &&
    (value.settings.bm25_weight ?? 0.3) === 0
  )
  async function save(event: React.FormEvent) {
    event.preventDefault()
    if (!value || saving || deleting || nameError || hybridZeroWeights) return
    setSaving(true); setError("")
    try {
      const saved = await saveKnowledgeSettings(kbId, {
        name: trimmedName,
        description: value.description,
        settings: value.settings,
        settings_revision: value.settings_revision
      })
      toast.success(t("Knowledge base settings saved"))
      onSaved(saved)
      onOpenChange(false)
    }
    catch (e) { setError(e instanceof Error ? e.message : t("Failed to save")) }
    finally { setSaving(false) }
  }
  async function handleDelete() {
    if (deleting || saving) return
    setDeleting(true)
    setDeleteError("")
    try {
      await deleteKnowledgeBase(kbId)
      toast.success(t("Knowledge base deleted"))
      setConfirmDelete(false)
      onOpenChange(false)
      onDeleted?.()
    } catch (e) {
      setDeleteError(e instanceof Error ? e.message : t("Request failed"))
    } finally {
      setDeleting(false)
    }
  }
  return <>
    <Dialog open={open} onOpenChange={next => { if (!saving && !deleting) onOpenChange(next) }}><DialogContent className="max-h-[85vh] overflow-auto sm:max-w-2xl">
      <DialogHeader><DialogTitle>{t("Knowledge base settings")}</DialogTitle></DialogHeader>
      {!value ? (
        error ? (
          <div className="grid min-h-40 place-content-center justify-items-center gap-3 text-center">
            <p role="alert" className="text-sm text-destructive">{error}</p>
            <Button type="button" variant="outline" size="sm" onClick={() => setReload(v => v + 1)}>{t("Retry")}</Button>
          </div>
        ) : (
          <div className="grid min-h-40 place-items-center text-muted-foreground" role="status" aria-label={t("Loading")}>
            <Spinner className="size-5" />
          </div>
        )
      ) : <>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <form onSubmit={save} className="grid gap-6">
          <section className="grid gap-3">
            <Label className="grid gap-2 text-sm">{t("Name")}<Input value={value.name} required maxLength={255} onChange={e => setValue({ ...value, name: e.target.value })} /></Label>
            {nameError && <p role="alert" className="text-xs text-destructive">{nameError}</p>}
            <Label className="grid gap-2 text-sm">{t("Description")}<Textarea value={value.description} onChange={e => setValue({ ...value, description: e.target.value })} /></Label>
          </section>
          <section className="grid gap-4"><h3 className="text-sm font-semibold">{t("Parsing & chunking")}</h3><p className="text-xs text-muted-foreground">{t("Parsers are chosen by file type. Chunking changes apply on the next indexing run.")}</p>
            <div className="grid grid-cols-2 gap-4"><Label className="grid gap-2 text-sm">{t("Chunking method")}<Select value={value.settings.chunker} onValueChange={v => change("chunker", v as "title" | "token")}><SelectTrigger className="w-full"><SelectValue>{value.settings.chunker === "title" ? t("By heading") : value.settings.chunker === "token" ? t("By token") : value.settings.chunker}</SelectValue></SelectTrigger><SelectContent><SelectItem value="title">{t("By heading")}</SelectItem><SelectItem value="token">{t("By token")}</SelectItem></SelectContent></Select></Label>
              <Label className="grid gap-2 text-sm">{t("Tokens per chunk")}<Input type="number" min={32} max={8192} required value={value.settings.chunk_token_size} onChange={e => change("chunk_token_size", Number(e.target.value))} /></Label>
              {value.settings.chunker === "title" && <><Label className="grid gap-2 text-sm">{t("Heading strategy")}<Select value={value.settings.title_method} onValueChange={v => change("title_method", v as "hierarchy" | "group")}><SelectTrigger className="w-full"><SelectValue>{value.settings.title_method === "hierarchy" ? t("By hierarchy") : value.settings.title_method === "group" ? t("By heading group") : value.settings.title_method}</SelectValue></SelectTrigger><SelectContent><SelectItem value="hierarchy">{t("By hierarchy")}</SelectItem><SelectItem value="group">{t("By heading group")}</SelectItem></SelectContent></Select></Label><Label className="grid gap-2 text-sm">{t("Target level")}<Input type="number" min={1} max={6} required value={value.settings.target_level} onChange={e => change("target_level", Number(e.target.value))} /></Label></>}
            </div>
            <Label className="grid gap-2 text-sm">{t("Embedding model")}<Input value={value.embedding_model_spec ?? value.settings.embedding_model_spec ?? ""} disabled={!!value.embedding_model_spec} placeholder={t("Use platform default model")} onChange={e => change("embedding_model_spec", e.target.value.trim() || null)} /></Label>
            {value.embedding_model_spec && <p className="text-xs text-muted-foreground">{t("This collection is bound to an indexing model.")}</p>}
          </section>
          <section className="grid gap-4"><h3 className="text-sm font-semibold">{t("Retrieval settings")}</h3>
            <RetrievalControls value={value.settings} capabilities={value.capabilities}
              onChange={patch => setValue({ ...value, settings: { ...value.settings, ...patch } })} />
            <div className="grid grid-cols-3 gap-3">
            <Label className="grid gap-2 text-sm">{t("Top K")}<Input type="number" min={1} max={100} required value={value.settings.top_k} onChange={e => change("top_k", Number(e.target.value))} /></Label>
            <Label className="grid gap-2 text-sm">{t("Candidate limit")}<Input type="number" min={1} max={200} required value={value.settings.candidate_limit} onChange={e => change("candidate_limit", Number(e.target.value))} /></Label>
            <Label className="grid gap-2 text-sm">{t("Minimum similarity")}<Input type="number" min={-1} max={1} step={0.01} disabled={!!value.settings.search_mode && value.settings.search_mode !== "vector"} value={value.settings.min_score ?? ""} placeholder={t("No limit")} onChange={e => change("min_score", e.target.value === "" ? null : Number(e.target.value))} /></Label>
          </div><Label className="flex items-center gap-2 text-sm"><Checkbox checked={value.settings.rerank} onCheckedChange={v => change("rerank", v === true)} />{t("Use platform rerank model")}</Label></section>
          <DialogFooter><Button type="button" variant="outline" disabled={saving || deleting} onClick={() => onOpenChange(false)}>{t("Cancel")}</Button><Button type="submit" disabled={saving || deleting || Boolean(nameError) || hybridZeroWeights}>{saving && <Spinner />}{t("Save settings")}</Button></DialogFooter>
        </form>
        <section className="grid gap-3 border-t border-border pt-4">
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-destructive-border bg-destructive-muted/40 p-4">
            <div className="grid gap-1">
              <h3 className="text-sm font-semibold text-destructive">{t("Delete knowledge base")}</h3>
              <p className="text-xs text-muted-foreground">{t("This will permanently delete {{name}} and all of its files.", { name: loadedName || value.name })}</p>
            </div>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              disabled={saving || deleting}
              onClick={() => { setDeleteError(""); setConfirmDelete(true) }}
            >
              {t("Delete knowledge base")}
            </Button>
          </div>
        </section>
      </>}
    </DialogContent></Dialog>
    <Dialog open={confirmDelete} onOpenChange={next => { if (!deleting) setConfirmDelete(next) }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("Delete this knowledge base?")}</DialogTitle>
          <DialogDescription>
            {t("This will permanently delete {{name}} and all of its files.", { name: loadedName || value?.name || "" })}
          </DialogDescription>
        </DialogHeader>
        {deleteError && <p role="alert" className="text-sm text-destructive">{deleteError}</p>}
        <DialogFooter>
          <Button type="button" variant="outline" disabled={deleting} onClick={() => setConfirmDelete(false)}>
            {t("Cancel")}
          </Button>
          <Button type="button" variant="destructive" disabled={deleting} onClick={handleDelete}>
            {deleting && <Spinner />}
            {t("Delete knowledge base")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </>
}
