import { useEffect, useRef, useState } from "react"
import { toast } from "sonner"
import type { CatalogBase } from "@/api/knowledge-catalog"
import { registerCatalogImport, stageCatalogImport, type ImportSource } from "@/api/knowledge-import"
import type { OcrEngine } from "@/api/knowledge-ocr"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import { CatalogOcrDialog } from "./CatalogOcrDialog"

type Props = { base: CatalogBase; onClose: () => void; onImported: () => void }

export function CatalogImportDialog(props: Props) {
  const { base } = props
  if (!base.can_manage || !base.supports_documents || base.kb_type !== "milvus") return null
  return <ImportForm key={base.kb_id} {...props} />
}

function ImportForm({ base, onClose, onImported }: Props) {
  const { t } = useTranslation()
  const [kind, setKind] = useState<ImportSource["kind"]>("files")
  const [files, setFiles] = useState<File[]>([])
  const [url, setUrl] = useState("")
  const [threadId, setThreadId] = useState("@personal")
  const [pathText, setPathText] = useState("")
  const [mode, setMode] = useState<"add" | "parse" | "index">("index")
  const [ocr, setOcr] = useState<OcrEngine>()
  const [showOcr, setShowOcr] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [stages, setStages] = useState<Awaited<ReturnType<typeof stageCatalogImport>> | null>(null)
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])

  const locked = busy || Boolean(stages)
  const modes = { add: t("Save only"), parse: t("Parse"), index: t("Parse and index") }
  const paths = [...new Set(pathText.split("\n").map(path => path.trim()).filter(Boolean))]
  const names = kind === "files" ? files.map(file => file.name) : kind === "workspace" ? paths : []
  const ocrFormats = [...new Set(names.flatMap(name => name.toLowerCase().match(/\.(?:pdf|jpe?g|png|bmp|tiff?|webp)$/)?.[0] ?? []))]
  const supportsOcr = mode !== "add" && ocrFormats.length > 0
  const invalidFiles = files.length > 500 || files.some(file => !file.size || file.size > 100 * 1024 * 1024)
  const invalidPaths = paths.length > 100 || paths.some(path => !path.startsWith("/workspace/") || path.split("/").includes(".."))
  const ready = kind === "files" ? files.length && !invalidFiles
    : kind === "url" ? url.trim() : threadId.trim() && paths.length && !invalidPaths

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (!ready || request.current) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError("")
    try {
      const source: ImportSource = kind === "files" ? { kind, files }
        : kind === "url" ? { kind, url: url.trim() }
          : { kind, thread_id: threadId.trim(), paths }
      const pending = stages ?? await stageCatalogImport(base.kb_id, source, controller.signal)
      if (controller.signal.aborted) return
      setStages(pending)
      const result = await registerCatalogImport(base.kb_id, pending, mode, controller.signal, supportsOcr ? ocr?.id : undefined)
      if (controller.signal.aborted) return
      const failures = result.errors.join("\n")
      if (!result.added) {
        setError(failures)
        setStages(null)
        return
      }
      toast.success(t("Imported {{count}} documents", { count: result.added }), {
        description: result.jobId ? t("Processing job {{id}} queued", { id: result.jobId }) : undefined
      })
      if (result.errors.length) {
        toast.error(t("{{count}} documents failed to import", { count: result.errors.length }), {
          description: failures
        })
      }
      onImported()
      onClose()
    } catch (caught) {
      if (!controller.signal.aborted) setError(caught instanceof Error ? caught.message : t("Request failed"))
    } finally {
      request.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
      <DialogContent className="max-h-[85vh] overflow-auto" showCloseButton={!busy}>
        <DialogHeader>
          <DialogTitle>{t("Import documents")}</DialogTitle>
          <DialogDescription className="break-all">{t("Import into {{name}}", { name: base.name })}</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="grid min-w-0 gap-4">
          <Tabs value={kind} className="gap-4" onValueChange={value => {
            setKind(value as ImportSource["kind"])
            setFiles([])
            setOcr(undefined)
            setError("")
          }}>
            <TabsList aria-label={t("Import source")} className="gap-5">
              <TabsTrigger disabled={locked} value="files">{t("Local files")}</TabsTrigger>
              <TabsTrigger disabled={locked} value="url">{t("Web page")}</TabsTrigger>
              <TabsTrigger disabled={locked} value="workspace">{t("Workspace")}</TabsTrigger>
            </TabsList>
            <TabsContent value="files" className="grid gap-2">
              <Label className="grid gap-2">{t("Upload files")}
                <Input type="file" multiple disabled={locked} onChange={event => {
                  setFiles(Array.from(event.target.files ?? []))
                  setOcr(undefined)
                }} />
              </Label>
              <p className={invalidFiles ? "text-xs text-destructive" : "text-xs text-muted-foreground"}>
                {t("Choose up to 500 files, at most 100 MiB each.")}
              </p>
            </TabsContent>
            <TabsContent value="url" className="grid gap-2">
              <Label className="grid gap-2">{t("Web page URL")}
                <Input type="url" pattern="https?://.+" disabled={locked} value={url} onChange={event => setUrl(event.target.value)} />
              </Label>
              <p className="text-xs text-muted-foreground">{t("Only HTML pages from allowed domains are supported.")}</p>
            </TabsContent>
            <TabsContent value="workspace" className="grid gap-4">
              <Label className="grid gap-2">{t("Thread ID")}
                <Input disabled={locked} value={threadId} onChange={event => { setThreadId(event.target.value); setOcr(undefined) }} />
              </Label>
              <p className="text-xs text-muted-foreground">{t("Use @personal for your personal workspace.")}</p>
              <Label className="grid gap-2">{t("File paths under /workspace, one per line")}
                <Textarea disabled={locked} placeholder="/workspace/report.md" value={pathText} onChange={event => {
                  setPathText(event.target.value)
                  setOcr(undefined)
                }} />
              </Label>
              {invalidPaths && <p role="alert" className="text-xs text-destructive">{t("Enter up to 100 file paths under /workspace.")}</p>}
            </TabsContent>
          </Tabs>
          <Label className="grid gap-2">{t("After import")}
            <Select disabled={locked} value={mode} onValueChange={value => { if (value) setMode(value as keyof typeof modes) }}>
              <SelectTrigger className="w-full"><SelectValue>{modes[mode]}</SelectValue></SelectTrigger>
              <SelectContent>{Object.entries(modes).map(([value, label]) =>
                <SelectItem value={value} key={value}>{label}</SelectItem>
              )}</SelectContent>
            </Select>
          </Label>
          {supportsOcr && (
            <div className="grid gap-2">
              <Button variant="outline" type="button" className="justify-between gap-2" disabled={locked}
                aria-haspopup="dialog" onClick={() => setShowOcr(true)}>
                {t("OCR engine")}
                <span className="truncate text-muted-foreground">{ocr?.name ?? t("Server default")}</span>
              </Button>
              {ocr && !["disable", "rapid_ocr"].includes(ocr.id) && (
                <p className="text-xs text-muted-foreground">
                  {t("This engine may send documents to an external service. Confirm you can share them before importing.")}
                </p>
              )}
            </div>
          )}
          {error && <p className="whitespace-pre-wrap text-sm text-destructive" role="alert">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>{t("Cancel")}</Button>
            <Button type="submit" disabled={!ready || busy}>{busy && <Spinner />}{stages && !busy ? t("Retry") : t("Import")}</Button>
          </DialogFooter>
        </form>
        {showOcr && supportsOcr && !locked && (
          <CatalogOcrDialog onClose={() => setShowOcr(false)} selection={{
            engine: ocr, extensions: ocrFormats,
            onChoose: engine => { setOcr(engine); setShowOcr(false) }
          }} />
        )}
      </DialogContent>
    </Dialog>
  )
}
