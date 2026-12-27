import { useState } from "react"
import { ChevronLeft, ChevronRight, KeyRound } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { useTranslation } from "@/i18n"
import { fields, parseJson, text } from "./tool-output"

type Page = {
  columns: string[]
  rows: (string | null)[][]
  offset: number
  has_more: boolean
  next_offset: number | null
  truncated: boolean
}

function isPage(data: Record<string, unknown>): data is Page {
  const { columns, rows, offset, has_more, next_offset, truncated } = data
  if (!Array.isArray(columns) || !columns.length || columns.length > 32 ||
    !columns.every((item) => typeof item === "string" && item.length > 0)) return false
  if (!Array.isArray(rows) || rows.length > 50 || !rows.every((row) =>
    Array.isArray(row) && row.length === columns.length &&
      row.every((value) => value === null || typeof value === "string"))) return false
  if (typeof offset !== "number" || !Number.isSafeInteger(offset) || offset < 0 || offset > 10000 ||
    typeof has_more !== "boolean" || typeof truncated !== "boolean" || (has_more && !rows.length)) return false
  return next_offset === (has_more && offset + rows.length <= 10000 ? offset + rows.length : null)
}

const pageSize = 10

function MysqlRows({ page, label, headers, empty, keyIndex }: {
  page: Page
  label: string
  headers: string[]
  empty: string
  keyIndex?: number
}) {
  const { t } = useTranslation()
  const [index, setIndex] = useState(0)
  const count = Math.ceil(page.rows.length / pageSize)
  const current = Math.min(index, count - 1)
  const start = current * pageSize
  if (!page.rows.length) return <p className="text-muted-foreground">{empty}</p>
  return <>
    <div className="flex flex-wrap items-center gap-x-2 text-muted-foreground">
      <span aria-live="polite">{t("Rows {{start}}–{{end}}", {
        start: page.offset + start + 1,
        end: page.offset + Math.min(start + pageSize, page.rows.length),
      })}</span>
      {count > 1 && <>
        <Button type="button" variant="ghost" size="icon-xs" aria-label={t("Previous page")}
          disabled={current === 0} onClick={() => setIndex(current - 1)}><ChevronLeft /></Button>
        <span>{t("Page {{page}} of {{count}}", { page: current + 1, count })}</span>
        <Button type="button" variant="ghost" size="icon-xs" aria-label={t("Next page")}
          disabled={current + 1 >= count} onClick={() => setIndex(current + 1)}><ChevronRight /></Button>
      </>}
      {page.has_more && <span>{page.next_offset === null ? t("Offset limit reached")
        : t("More results at offset {{offset}}", { offset: page.next_offset })}</span>}
    </div>
    {page.truncated && <p className="text-warning">{t("Some values were shortened or omitted.")}</p>}
    <Table aria-label={label} className="text-xs">
      <TableHeader><TableRow>{headers.map((header, i) => (
        <TableHead scope="col" className="h-8 whitespace-nowrap px-2" key={i}>{header}</TableHead>
      ))}</TableRow></TableHeader>
      <TableBody>
        {page.rows.slice(start, start + pageSize).map((row, i) => (
          <TableRow key={start + i}>
            {row.map((value, j) => (
              <TableCell key={j} className="max-w-80 px-2 py-1 align-top font-mono whitespace-pre-wrap tabular-nums">
                {keyIndex === j && value === "PRI" && <KeyRound aria-hidden className="mr-1 inline size-3" />}
                {value === null ? <em className="text-muted-foreground">NULL</em> : value}
              </TableCell>
            ))}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  </>
}

function MysqlListTablesTool({ page }: { page: Page }) {
  const { t } = useTranslation()
  return <MysqlRows page={page} label={t("List MySQL tables")} empty={t("No tables found")}
    headers={[t("Table name"), t("Table type"), t("Comment")]} />
}

function MysqlDescribeTableTool({ page, table }: { page: Page; table: string }) {
  const { t } = useTranslation()
  return <MysqlRows page={page} label={table} empty={t("No columns found")} keyIndex={3}
    headers={[t("Column name"), t("Column type"), t("Nullable"), t("Key"), t("Default value"), t("Extra"), t("Comment")]} />
}

function MysqlQueryTool({ page, sql }: { page: Page; sql: string }) {
  const { t } = useTranslation()
  return <>
    <pre className="mb-2 max-h-24 overflow-auto font-mono whitespace-pre-wrap">{sql}</pre>
    <MysqlRows page={page} label={t("Query results")} empty={t("No rows returned")} headers={page.columns} />
  </>
}

export function renderMysqlResult(name: string, args: Record<string, unknown>, value: unknown) {
  const data = fields(parseJson(value))
  if (text(data.error)) return <p role="alert" className="text-destructive">{text(data.error)}</p>
  if (data.error || data.status === "error" || !isPage(data)) return null
  if (name === "mysql_list_tables" && data.columns.join(",") === "TABLE_NAME,TABLE_TYPE,TABLE_COMMENT") {
    return <MysqlListTablesTool page={data} />
  }
  if (name === "mysql_describe_table" && text(args.table_name) &&
    data.columns.join(",") === "COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_KEY,COLUMN_DEFAULT,EXTRA,COLUMN_COMMENT") {
    return <MysqlDescribeTableTool table={text(args.table_name)} page={data} />
  }
  const sql = text(args.sql) || text(args.query)
  if (name === "mysql_query" && sql) return <MysqlQueryTool page={data} sql={sql} />
  return null
}
