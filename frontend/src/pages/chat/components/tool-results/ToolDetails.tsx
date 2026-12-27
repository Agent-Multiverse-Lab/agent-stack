import { useState } from "react"
import { ChevronRight } from "lucide-react"
import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"
import { cn } from "@/lib/utils"
import type { ImagePreview } from "@/pages/chat/image-result"
import { ImageTool } from "./ImageTool"
import { renderFileResult } from "./FileResult"
import { renderKnowledgeDocumentResult } from "./KnowledgeDocumentResult"
import { renderMysqlResult } from "./MysqlResult"
import { renderOcrParseFileTool } from "./OcrParseFileTool"
import { renderSearchResult } from "./SearchResult"
import { textBlock, toolSummary } from "./tool-output"

export function formatValue(value: unknown): string {
  if (typeof value === "string") return value
  return JSON.stringify(value, null, 2) ?? String(value)
}

interface Props {
  image?: ImagePreview
  name: string
  args: Record<string, unknown>
  output: unknown
  completed: boolean
  sections: { label: string; value: unknown }[]
}

export function ToolDetails({ image, name, args, output, completed, sections }: Props) {
  const { t } = useTranslation()
  const [showDetails, setShowDetails] = useState(false)

  function renderResult() {
    if (!completed || output == null) return null
    if (image) {
      return (
        <ImageTool
          key={`${image.threadId}:${image.path}`}
          image={image}
          prompt={typeof args.prompt === "string" ? args.prompt : ""}
        />
      )
    }
    const value = textBlock(output)
    switch (name) {
      case "web_search":
      case "web_fetch":
      case "knowledge_search":
        return renderSearchResult(name, value, t)
      case "mysql_list_tables":
      case "mysql_describe_table":
      case "mysql_query":
        return renderMysqlResult(name, args, value)
      case "list_kbs":
      case "search_file":
      case "find_kb_document":
      case "open_kb_document":
        return renderKnowledgeDocumentResult(name, value, t)
      case "ocr_parse_file":
        return renderOcrParseFileTool(value, args, t)
      case "calculator": {
        const number = typeof value === "number" ? String(value) : value
        if (typeof number !== "string" || !/^-?\d+$/.test(number)) return null
        const expression = toolSummary(name, args)
        return (
          <p className="font-mono text-sm tabular-nums">
            {expression && <span className="text-muted-foreground">{expression} = </span>}
            <strong>{number}</strong>
          </p>
        )
      }
      default: return renderFileResult(name, args, value, t)
    }
  }

  const result = renderResult()
  return (
    <div className="ml-[6.5px] border-l border-muted-foreground/30 hover:border-muted-foreground/70 transition-colors duration-150 pl-3.5 my-1.5 flex min-w-0 flex-col gap-2">
      {result && (
        <>
          <div className="max-h-72 min-w-0 overflow-auto rounded-md bg-muted/50 p-2.5 text-xs leading-5 text-foreground/90 [overflow-wrap:anywhere]">
            {result}
          </div>
          <Button type="button" size="xs" variant="ghost" aria-expanded={showDetails}
            onClick={() => setShowDetails(!showDetails)} className="self-start px-0.5 text-muted-foreground">
            <ChevronRight aria-hidden className={cn("size-3", showDetails && "rotate-90")} />
            {showDetails ? t("Collapse") : t("View details")}
          </Button>
        </>
      )}
      {sections.map(({ label, value }) => {
        if (result && !showDetails && (label === "Arguments" || label === "Output")) return null
        return (
          <div key={label} className="w-full min-w-0">
            <span className="mb-0.5 block text-[11.5px] font-medium text-muted-foreground/70">{t(label)}</span>
            <pre className={cn(
              "m-0 max-h-60 w-full overflow-auto rounded-md bg-muted/50 border border-border/40 p-2 font-mono text-[11.5px] leading-5 whitespace-pre-wrap break-words tabular-nums text-foreground/85",
              label === "Error" && "bg-destructive/10 text-destructive border-destructive/20",
            )}>
              {formatValue(value)}
            </pre>
          </div>
        )
      })}
    </div>
  )
}
