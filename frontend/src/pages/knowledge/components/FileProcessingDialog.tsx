import { useState } from "react"

import type { KnowledgeChunkPreset, KnowledgeFile, KnowledgeProcessingOptions } from "@/api/knowledge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { useTranslation } from "@/i18n"

interface Props {
  files: KnowledgeFile[]
  operation: "parse" | "index"
  modelUnavailable: boolean
  busy: boolean
  onSubmit: (params: KnowledgeProcessingOptions) => void
  onClose: () => void
}

type Preset = KnowledgeChunkPreset | "inherit"

export function FileProcessingDialog({ files, operation, modelUnavailable, busy, onSubmit, onClose }: Props) {
  const { t } = useTranslation()
  const [autoIndex, setAutoIndex] = useState(false)
  const [ocr, setOcr] = useState(false)
  const [textOnly, setTextOnly] = useState(false)
  const [preset, setPreset] = useState<Preset>("inherit")
  const [tokens, setTokens] = useState("512")
  const [overlap, setOverlap] = useState("0")
  const [delimiter, setDelimiter] = useState("\\n")
  const presets: Record<Preset, string> = {
    inherit: t("Use existing settings"),
    general: t("General"),
    qa: t("Question and answer"),
    book: t("Book chapters"),
    laws: t("Legal articles"),
    semantic: t("Semantic"),
    separator: t("Strict separator")
  }
  const parse = operation === "parse"
  const shouldIndex = !parse || autoIndex
  const canOcr = parse && files.some(file => /\.(pdf|png|jpe?g|webp|bmp|gif|tiff?)$/i.test(file.original_file_name))
  const hasHtml = parse && files.some(file => /\.html?$/i.test(file.original_file_name))
  const customSize = preset !== "inherit" && preset !== "qa"
  const customOverlap = customSize && preset !== "semantic"
  const customDelimiter = preset === "separator" || preset === "general"
  const disabled = busy || (shouldIndex && modelUnavailable) || files.length > 500

  function submit(event: React.FormEvent) {
    event.preventDefault()
    if (disabled) return
    const params: KnowledgeProcessingOptions = {}
    if (parse) {
      params.auto_index = autoIndex
      if (canOcr && ocr) params.ocr_engine = "rapid_ocr"
      if (hasHtml && textOnly) params.html_text_only = true
    }
    if (shouldIndex && preset !== "inherit") {
      params.chunk_preset_id = preset
      if (customSize) {
        params.chunk_parser_config = { chunk_token_num: Number(tokens) }
        if (customOverlap) params.chunk_parser_config.overlapped_percent = Number(overlap)
        if (customDelimiter) params.chunk_parser_config.delimiter = delimiter
      }
    }
    onSubmit(params)
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
      <DialogContent showCloseButton={!busy} className="max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t("Processing options")}</DialogTitle>
          <DialogDescription>{t("Processing settings are saved for the selected files only.")}</DialogDescription>
        </DialogHeader>
        <p className="truncate rounded-md bg-muted px-3 py-2 text-xs" title={files[0]?.original_file_name}>
          {files.length === 1 ? files[0]?.original_file_name : t("{{count}} files selected", { count: files.length })}
        </p>
        <form onSubmit={submit} className="grid min-w-0 gap-4">
          {parse && (
            <div className="grid gap-3">
              {canOcr && <Label><Checkbox checked={ocr} onCheckedChange={checked => setOcr(!!checked)} />{t("Use RapidOCR for PDFs and images")}</Label>}
              {hasHtml && <Label><Checkbox checked={textOnly} onCheckedChange={checked => setTextOnly(!!checked)} />{t("Extract plain text from HTML")}</Label>}
              <Label><Checkbox disabled={modelUnavailable} checked={autoIndex} onCheckedChange={checked => setAutoIndex(!!checked)} />{t("Build index after parsing")}</Label>
            </div>
          )}
          {shouldIndex && (
            <div className="grid gap-3">
              <Label className="grid gap-2">{t("Chunk preset")}
                <Select value={preset} onValueChange={value => { if (value) setPreset(value as Preset) }}>
                  <SelectTrigger className="w-full" aria-label={t("Chunk preset")}><SelectValue>{presets[preset]}</SelectValue></SelectTrigger>
                  <SelectContent>{Object.entries(presets).map(([key, name]) => <SelectItem key={key} value={key}>{name}</SelectItem>)}</SelectContent>
                </Select>
              </Label>
              {customSize && (
                <div className="grid grid-cols-2 gap-3">
                  <Label className="grid gap-2">{t("Tokens per chunk")}
                    <Input required type="number" min={1} max={65535} value={tokens} onChange={event => setTokens(event.target.value)} />
                  </Label>
                  {customOverlap && <Label className="grid gap-2">{t("Overlap (%)")}
                    <Input required type="number" min={0} max={99} value={overlap} onChange={event => setOverlap(event.target.value)} />
                  </Label>}
                </div>
              )}
              {customDelimiter && (
                <Label className="grid gap-2">{t("Delimiter")}
                  <Input required maxLength={256} value={delimiter} onChange={event => setDelimiter(event.target.value)} />
                </Label>
              )}
            </div>
          )}
          {files.length > 500 && <p role="alert" className="text-xs text-destructive">{t("Select up to 500 files per task.")}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>{t("Cancel")}</Button>
            <Button type="submit" disabled={disabled}>{parse ? t("Start parsing") : t("Build index")}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
