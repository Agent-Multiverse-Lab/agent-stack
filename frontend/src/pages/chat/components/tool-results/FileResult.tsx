import { useState } from "react"
import type { TFunction } from "i18next"
import folder from "@/assets/folder.svg"
import { FileTypeIcon } from "@/components/common/FileTypeIcon"
import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"
import { cn } from "@/lib/utils"
import { commandFooter, fields, filePaths, grepRows, text, type FileRow } from "./tool-output"

function FileList({ rows, empty }: { rows: FileRow[]; empty: string }) {
  const { t } = useTranslation()
  const [limit, setLimit] = useState(50)
  if (!rows.length) return <p>{empty}</p>
  return (
    <>
      <p className="mb-1 text-muted-foreground">{t("Output")} · {rows.length}</p>
      <ul className="space-y-1">
        {rows.slice(0, limit).map(({ path, count, lines }, index) => (
          <li key={index}>
            <div className="flex items-center gap-2">
              {path.endsWith("/")
                ? <img src={folder} alt={t("Folder")} className="size-4 shrink-0" />
                : <FileTypeIcon name={/\.(?:constructor|__proto__)$/i.test(path) ? "" : path} className="size-4" />}
              <code className="min-w-0 whitespace-pre-wrap">{path}</code>
              {count && <span className="ml-auto font-mono text-muted-foreground">{count}</span>}
            </div>
            {lines && <pre className="ml-3 whitespace-pre-wrap text-foreground/80">{lines.join("\n")}</pre>}
          </li>
        ))}
      </ul>
      {rows.length > limit && (
        <Button variant="ghost" size="xs" type="button" onClick={() => setLimit(limit + 50)}>
          {t("Load more")}
        </Button>
      )}
    </>
  )
}

function readFile(value: unknown, t: TFunction) {
  const block = Array.isArray(value) && value.length === 1 ? fields(value[0]) : {}
  if (typeof block.base64 === "string" && typeof block.mime_type === "string") {
    return <span>{t("File content")} · {block.mime_type}</span>
  }
  if (typeof value !== "string") return null
  if (!value || /^(?: *\d+\t)?System reminder: File exists but has empty contents$/.test(value)) {
    return <p>{t("This file is empty")}</p>
  }
  const rows = value.split("\n")
  if (rows.every((line) => /^ *\d+(?:\.\d+)?\t/.test(line))) {
    return (
      <div className="flex gap-3 font-mono">
        <pre className="select-none text-right text-muted-foreground">{rows.map((line) =>
          line.slice(0, line.indexOf("\t")).trim()).join("\n")}</pre>
        <pre>{rows.map((line) => line.slice(line.indexOf("\t") + 1)).join("\n")}</pre>
      </div>
    )
  }
  return <pre className="whitespace-pre-wrap">{value}</pre>
}

function commandResult(command: string, value: string) {
  const footer = commandFooter(value)
  return (
    <div className="space-y-1 font-mono">
      {command && <pre className="whitespace-pre-wrap font-medium">$ {command}</pre>}
      <pre className="whitespace-pre-wrap">{value.slice(0, footer?.index)}</pre>
      {footer && <pre className={cn("whitespace-pre-wrap", footer[2] === "0" ? "text-muted-foreground" : "text-destructive")}>
        {footer[0].slice(1)}
      </pre>}
    </div>
  )
}

export function renderFileResult(name: string, args: Record<string, unknown>, value: unknown, t: TFunction) {
  if (typeof value === "string" && value.length > 1_000_000) return null
  switch (name) {
    case "ls":
    case "glob": {
      const paths = filePaths(value)
      if (!paths) return null
      const warning = paths.at(-1)?.startsWith("... [results truncated,") ? paths.at(-1) : undefined
      const entries = warning ? paths.slice(0, -1) : paths
      if (!entries.every((path) => path.startsWith("/"))) return null
      return <>
        {warning && <p className="text-warning">{warning}</p>}
        {(!warning || entries.length > 0) && <FileList rows={entries.map((path) => ({ path }))}
          empty={t(name === "ls" ? "This folder is empty" : "No matching files")} />}
      </>
    }
    case "grep": {
      const rows = grepRows(text(value), args.output_mode)
      return rows && <FileList rows={rows} empty={t("No matching files")} />
    }
    case "read_file": return readFile(value, t)
    case "write_file":
      if (typeof args.content !== "string" || typeof value !== "string" || !value.startsWith("Updated file ")) return null
      return <>
        <p className="mb-1 text-muted-foreground">{value}</p>
        <pre className="whitespace-pre-wrap">{args.content || t("This file is empty")}</pre>
      </>
    case "edit_file":
      if (typeof args.old_string !== "string" || typeof args.new_string !== "string" ||
          typeof value !== "string" || !value.startsWith("Successfully replaced ")) return null
      return <>
        <p className="mb-1 text-muted-foreground">{value}</p>
        <pre className="whitespace-pre-wrap text-destructive">{args.old_string.replace(/^/gm, "− ")}</pre>
        <pre className="whitespace-pre-wrap text-success">{args.new_string.replace(/^/gm, "+ ")}</pre>
      </>
    case "execute": return typeof value === "string" ? commandResult(text(args.command), value) : null
    default: return null
  }
}
