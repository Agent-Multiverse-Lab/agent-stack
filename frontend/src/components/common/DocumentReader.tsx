import { useEffect, useRef, useState } from "react"
import { BookOpen, Download, Pencil, RotateCcw } from "lucide-react"
import { toast } from "sonner"

import { getKnowledgeFileMarkdown, getOriginalFile, reparseKnowledgeFile, saveKnowledgeDownload, saveKnowledgeMarkdown } from "@/api/knowledge"
import type { KnowledgeFile, KnowledgeFileMarkdownResponse, KnowledgeSource } from "@/api/knowledge"
import { Button } from "@/components/ui/button"
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"

interface ReaderProps {
  kbId: string
  fileId: string
  source?: KnowledgeSource | null
  file?: KnowledgeFile
  onChange?: () => void
}

export function SourceButton({ kbId, fileId, source, label }: ReaderProps & { label?: string }) {
  const [open, setOpen] = useState(false)
  const { t } = useTranslation()
  return <>
    <Button variant="ghost" size="sm" className="text-xs text-primary" onClick={() => setOpen(true)}>
      <BookOpen />{label ?? t("View document")}
      {source?.start_line && <span className="tabular-nums">L{source.start_line}{source.end_line !== source.start_line && `–${source.end_line}`}</span>}
    </Button>
    {open && <Sheet open onOpenChange={setOpen}>
      <SheetContent className="gap-0 data-[side=right]:w-full data-[side=right]:max-w-2xl">
        <SheetHeader className="border-b p-4"><SheetTitle>{t("Document preview")}</SheetTitle></SheetHeader>
        <DocumentReader kbId={kbId} fileId={fileId} source={source} />
      </SheetContent>
    </Sheet>}
  </>
}

function OriginalFile({ kbId, file }: { kbId: string; file: KnowledgeFile }) {
  const { t } = useTranslation()
  const [content, setContent] = useState<{ blob: Blob; url?: string; text?: string }>()
  const [error, setError] = useState("")
  const name = file.original_file_name
  useEffect(() => {
    let active = true
    let url = ""
    getOriginalFile(kbId, file.file_id).then(async blob => {
      if (!active) return
      if (/\.(png|jpe?g|gif|webp|bmp)$/i.test(name)) {
        url = URL.createObjectURL(blob)
        setContent({ blob, url })
      } else if (/\.(txt|md|markdown|csv|html?)$/i.test(name)) {
        const text = await blob.text()
        if (active) setContent({ blob, text })
      } else if (/\.pdf$/i.test(name)) {
        url = URL.createObjectURL(blob.slice(0, blob.size, "application/pdf"))
        setContent({ blob, url })
      } else setContent({ blob })
    }).catch((e: unknown) => { if (active) setError(e instanceof Error ? e.message : t("Request failed")) })
    return () => { active = false; if (url) URL.revokeObjectURL(url) }
  }, [kbId, file.file_id, name, t])
  if (error) return <p role="alert" className="p-4 text-destructive">{error}</p>
  if (!content) return <Spinner className="m-4" />
  return <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-auto p-4">
    <Button variant="outline" size="sm" className="self-start" onClick={() => saveKnowledgeDownload(content.blob, name)}><Download />{t("Download original")}</Button>
    {content.url ? /\.pdf$/i.test(name)
      ? <iframe title={name} src={content.url} className="min-h-72 w-full flex-1" />
      : <img alt={name} src={content.url} className="max-w-full object-contain" />
      : <pre className="whitespace-pre-wrap break-words text-xs">{content.text ?? t("Download this file to view its contents.")}</pre>}
  </div>
}

export function DocumentReader({ kbId, fileId, file, source, onChange }: ReaderProps) {
  const { t } = useTranslation()
  const [doc, setDoc] = useState<KnowledgeFileMarkdownResponse>()
  const [original, setOriginal] = useState(Boolean(file && !file.markdown_object_name))
  const [error, setError] = useState("")
  const [reload, setReload] = useState(0)
  const [draft, setDraft] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const anchor = useRef<HTMLDivElement>(null)
  const canEdit = file && ["parsed", "indexed", "extracted"].includes(file.status)
  const hasText = !file || !!file.markdown_object_name
  useEffect(() => {
    if (!hasText) return
    let active = true
    setError("")
    setDoc(undefined)
    getKnowledgeFileMarkdown(kbId, fileId)
      .then(result => { if (active) setDoc(result) })
      .catch((e: unknown) => { if (active) setError(e instanceof Error ? e.message : t("Request failed")) })
    return () => { active = false }
  }, [kbId, fileId, hasText, reload, t])
  const stale = Boolean(source && doc && (source.revision !== doc.revision || source.generation !== doc.generation))
  useEffect(() => {
    if (!stale && doc && !original) anchor.current?.scrollIntoView?.({ block: "center" })
  }, [doc, stale, original])

  async function submit() {
    if (busy || !doc || !canEdit) return
    setBusy(true)
    setError("")
    try {
      if (draft !== null) {
        setDoc(await saveKnowledgeMarkdown(kbId, fileId, doc.revision, draft))
        setDraft(null)
        toast.success(t("Document saved. Build the index to make it searchable."))
      } else {
        await reparseKnowledgeFile(kbId, fileId, doc.revision)
        setConfirm(false)
        toast.success(t("Reparse task submitted"))
      }
      onChange?.()
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Operation failed"))
    } finally { setBusy(false) }
  }

  return <div className="flex min-h-0 flex-1 flex-col text-sm">
    <div className="flex flex-wrap items-center gap-2 border-b px-4 py-2">
      {file ? <>
        <Button size="sm" variant={original ? "secondary" : "ghost"} disabled={draft !== null || busy} onClick={() => setOriginal(true)}>{t("Original")}</Button>
        <Button size="sm" variant={!original ? "secondary" : "ghost"} disabled={!hasText} onClick={() => setOriginal(false)}>{t("Parsed text")}</Button>
      </> : <strong className="min-w-0 flex-1 truncate">{doc?.file_name ?? fileId}</strong>}
      {!original && doc && <span className="ml-auto text-xs text-muted-foreground">{t("Revision {{revision}}", { revision: doc.revision })}</span>}
    </div>
    {original && file ? <OriginalFile kbId={kbId} file={file} /> : <>
      {error && <div className="p-3 text-xs text-destructive" role="alert">{error}
        {!doc && <Button size="sm" variant="ghost" onClick={() => setReload(v => v + 1)}>{t("Retry")}</Button>}
      </div>}
      {!doc && !error && <Spinner className="m-4" />}
      {stale && <p role="alert" className="bg-muted p-4">{t("The document or index has been updated and this reference is no longer valid. Please search again.")}</p>}
      {doc && !stale && (draft !== null ?
        <Textarea aria-label={t("Edit Markdown")} className="min-h-40 flex-1 resize-none rounded-none border-0 p-4 font-mono text-sm" value={draft} disabled={busy} onChange={e => setDraft(e.target.value)} />
        : <div className="min-h-0 flex-1 overflow-auto py-4">
          {doc.markdown.split(/\r\n?|\n/).map((text, i) => {
            const line = i + 1
            const marked = source?.start_line && source.end_line && line >= source.start_line && line <= source.end_line
            return <div key={line} ref={line === source?.start_line ? anchor : undefined}
              className={`flex gap-3 px-4 text-[13px] leading-6 ${marked ? "bg-selection text-selection-foreground" : ""}`}>
              <span aria-hidden className="w-8 shrink-0 select-none text-right font-mono text-[11px] text-muted-foreground">{line}</span>
              <span className="min-w-0 whitespace-pre-wrap [overflow-wrap:anywhere]">{text}</span>
            </div>
          })}
        </div>)}
      {canEdit && doc && <div className="flex flex-wrap items-center gap-2 border-t p-3">
        {draft !== null || confirm ? <>
          <p className="w-full text-xs text-muted-foreground">{confirm ? t("Reparsing replaces the current text with the original file. Existing indexes and knowledge graph will be invalidated and must be rebuilt.") : t("Saving invalidates existing indexes and knowledge graph. You will need to rebuild the index and re-extract the graph.")}</p>
          <Button size="sm" disabled={busy || (draft !== null && (!draft.trim() || draft === doc.markdown))} onClick={submit}>{busy && <Spinner />}{confirm ? t("Confirm reparse") : t("Save text")}</Button>
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => { setDraft(null); setConfirm(false); setError("") }}>{t("Cancel")}</Button>
        </> : <>
          <Button size="sm" variant="outline" onClick={() => setDraft(doc.markdown)}><Pencil />{t("Edit text")}</Button>
          <Button size="sm" variant="ghost" onClick={() => setConfirm(true)}><RotateCcw />{t("Reparse from original")}</Button>
        </>}
      </div>}
    </>}
  </div>
}
