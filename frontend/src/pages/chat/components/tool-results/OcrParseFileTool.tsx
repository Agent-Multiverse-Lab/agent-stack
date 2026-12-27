import type { TFunction } from "i18next"
import { fields, parseJson, text, textBlock } from "./tool-output"

export function ocrSummary(args: Record<string, unknown>, output: unknown) {
  const data = fields(parseJson(textBlock(output)))
  const path = text(data.source_path) || text(args.file_path)
  const engine = text(data.ocr_engine) || text(args.ocr_engine)
  return [path.split(/[/\\]/).at(-1), engine].filter(Boolean).join(" · ")
}

export function renderOcrParseFileTool(value: unknown, args: Record<string, unknown>, t: TFunction) {
  const data = fields(parseJson(value))
  if (text(data.error)) return <p role="alert" className="text-destructive">{text(data.error)}</p>
  if (data.error || data.status === "error") return null

  const source = text(data.source_path) || text(args.file_path)
  const path = text(data.parsed_path)
  const engine = text(data.ocr_engine)
  const { char_count: count, preview, truncated } = data
  if (!source || !path || !engine || typeof count !== "number" || !Number.isSafeInteger(count) || count < 0 ||
      typeof preview !== "string" || typeof truncated !== "boolean") return null

  return (
    <div className="flex min-w-0 flex-col gap-2">
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] items-baseline gap-x-2 gap-y-1">
        <dt className="text-muted-foreground">{t("Source file")}</dt>
        <dd className="font-mono">{source}</dd>
        <dt className="text-muted-foreground">{t("OCR engine")}</dt>
        <dd>{engine}</dd>
        <dt className="text-muted-foreground">{t("Result file")}</dt>
        <dd className="font-mono">{path}</dd>
        <dt className="text-muted-foreground">{t("Character count")}</dt>
        <dd className="tabular-nums">{count}</dd>
      </dl>
      {preview && <pre className="m-0 whitespace-pre-wrap rounded-md bg-background/70 p-2">{preview}</pre>}
      {count === 0 && <p className="text-muted-foreground">{t("No text was extracted.")}</p>}
      {truncated && <p className="text-muted-foreground">{t("Preview truncated. Read the result file for the full text.")}</p>}
    </div>
  )
}
