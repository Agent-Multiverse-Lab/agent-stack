type Fields = Record<string, unknown>

export function fields(value: unknown): Fields {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Fields : {}
}

export function text(value: unknown) {
  return typeof value === "string" ? value : ""
}

export function parseJson(value: unknown): unknown {
  if (typeof value !== "string" || value.length > 1_000_000) return value
  try {
    return JSON.parse(value)
  } catch {
    return value
  }
}

export function textBlock(value: unknown): unknown {
  if (Array.isArray(value) && value.length === 1 && fields(value[0]).type === "text") {
    return fields(value[0]).text
  }
  return value
}

function lineCount(value: unknown) {
  const content = text(value)
  if (!content) return 0
  return (content.match(/\n/g)?.length ?? 0) + (content.endsWith("\n") ? 0 : 1)
}

export function toolSummary(name: string, args: Fields) {
  const path = text(args.file_path) || text(args.path)
  switch (name) {
    case "generate_image":
    case "text_to_img_qwen_image":
    case "edit_image": return text(args.prompt)
    case "ls": return path || "/"
    case "read_file": {
      const skill = /(?:^|\/)([^/]+)\/SKILL\.md$/.exec(path)
      const label = skill ? `Skill · ${skill[1]}` : path
      const offset = args.offset ?? 0
      if (typeof offset !== "number" || offset < 0 || !Number.isSafeInteger(offset)) return label
      if (typeof args.limit === "number" && args.limit > 0 && Number.isSafeInteger(offset + args.limit)) {
        return `${label} · L${offset + 1}–${offset + args.limit}`
      }
      return offset ? `${label} · L${offset + 1}…` : label
    }
    case "edit_file":
      return typeof args.old_string === "string" && typeof args.new_string === "string"
        ? `${path} · −${lineCount(args.old_string)} +${lineCount(args.new_string)}` : path
    case "write_file":
      return typeof args.content === "string" ? `${path} · +${lineCount(args.content)}` : path
    case "search_file": return [text(args.query), text(args.kb_id)].filter(Boolean).join(" · ")
    case "find_kb_document":
    case "open_kb_document": {
      const line = typeof args.start_line === "number" && Number.isSafeInteger(args.start_line) ? `L${args.start_line}` : ""
      return [text(args.query), text(args.file_id), line].filter(Boolean).join(" · ")
    }
    case "glob":
    case "grep": return [text(args.pattern), text(args.path), text(args.output_mode)].filter(Boolean).join(" · ")
    case "mysql_describe_table": return text(args.table_name)
    case "mysql_query": {
      const sql = (text(args.sql) || text(args.query)).replace(/\s+/g, " ").trim()
      return sql.length <= 50 ? sql : sql.slice(0, 50) + "…"
    }
    case "execute": return text(args.command)
    case "knowledge_search":
    case "web_search": return [text(args.query), text(args.kb_id)].filter(Boolean).join(" · ")
    case "web_fetch": return text(args.url)
    case "calculator":
      if (Number.isSafeInteger(args.a) && Number.isSafeInteger(args.b)) return `${args.a} + ${args.b}`
  }
  return ""
}

// A completed ToolMessage can still report a non-zero process exit.
export function commandFooter(value: string) {
  return /\n\[Command (succeeded|failed) with exit code (-?\d+)\](?:\n\[Output was truncated due to size limits\])?$/.exec(value)
}

// Deep Agents returns str(list[str]) for ls/glob. Accept only quoted paths,
// with either Python quote style. Fall back intact on unsupported escapes.
export function filePaths(value: unknown): string[] | null {
  const parsed = parseJson(value)
  if (Array.isArray(parsed) && parsed.every((item) => typeof item === "string")) return parsed
  if (typeof value !== "string" || value.length > 100_000 || !value.startsWith("[") || !value.endsWith("]")) return null
  const item = /\s*(?:'((?:[^'\\]|\\['"\\tnr])*)'|"((?:[^"\\]|\\['"\\tnr])*)")\s*([,\]])/y
  const paths: string[] = []
  item.lastIndex = 1
  while (item.lastIndex < value.length) {
    const match = item.exec(value)
    if (!match) return null
    const path = (match[1] ?? match[2]).replace(/\\(.)/g, (_, c: string) =>
      c === "n" ? "\n" : c === "t" ? "\t" : c === "r" ? "\r" : c)
    paths.push(path)
    if (match[3] === "]") return item.lastIndex === value.length ? paths : null
  }
  return null
}

export type FileRow = { path: string; count?: string; lines?: string[] }

export function grepRows(value: string, mode: unknown) {
  if (value === "No matches found") return []
  const rows: FileRow[] = []
  for (const line of value.split("\n")) {
    if (mode === "content") {
      if (line.startsWith("/") && line.endsWith(":")) {
        rows.push({ path: line.slice(0, -1), lines: [] })
      } else {
        const current = rows.at(-1)?.lines
        if (!current || !/^ {2}\d+: /.test(line)) return null
        current.push(line)
      }
    } else if (mode === "count") {
      const match = /^(\/.*): (\d+)$/.exec(line)
      if (!match) return null
      rows.push({ path: match[1], count: match[2] })
    } else if (line.startsWith("/") && (!mode || mode === "files_with_matches")) {
      rows.push({ path: line })
    } else return null
  }
  return rows.some((row) => row.lines?.length === 0) ? null : rows
}
