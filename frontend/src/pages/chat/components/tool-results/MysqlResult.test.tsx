import { cleanup, fireEvent, render, screen, within } from "@testing-library/react"
import { afterEach, expect, it } from "vitest"
import i18n from "@/i18n"
import { ToolCall } from "../ToolCall"

afterEach(async () => {
  cleanup()
  await i18n.changeLanguage("en")
})

const empty = { offset: 0, next_offset: null, has_more: false, truncated: false, rows: [] }
const sql = "SELECT id, description FROM orders\nWHERE status = 'shipped' ORDER BY id"

function open(name: string, args: unknown, output: unknown) {
  render(<ToolCall event={{ name, args, output, status: "completed" }} />)
  fireEvent.click(screen.getByRole("button"))
}

it("renders the authorized table list from a streamed tool message and keeps the raw receipt", () => {
  const page = { ...empty, columns: ["TABLE_NAME", "TABLE_TYPE", "TABLE_COMMENT"],
    rows: [["orders", "BASE TABLE", "Paid invoices"]] }
  const payload = JSON.stringify(page)
  open("mysql_list_tables", {}, { status: "success", content: [{ type: "text", text: payload }] })
  const table = screen.getByRole("table", { name: "List MySQL tables" })
  expect(within(table).getByText("Table name")).toBeTruthy()
  expect(within(table).getByText("orders")).toBeTruthy()
  expect(screen.queryByText("Output")).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "View details" }))
  const receipt = screen.getByText("Output").nextElementSibling?.textContent
  expect(JSON.parse(receipt ?? "null")).toEqual([{ type: "text", text: payload }])
  fireEvent.click(screen.getByRole("button", { name: "Collapse" }))
  expect(screen.queryByText("Output")).toBeNull()
})

it("identifies the described table and distinguishes null defaults from empty strings", () => {
  const page = { ...empty,
    columns: ["COLUMN_NAME", "COLUMN_TYPE", "IS_NULLABLE", "COLUMN_KEY", "COLUMN_DEFAULT", "EXTRA", "COLUMN_COMMENT"],
    rows: [["id", "bigint", "NO", "PRI", null, "auto_increment", ""]] }
  open("mysql_describe_table", '{"table_name":"orders"}', JSON.stringify(page))
  expect(screen.getByText("Describe MySQL table")).toBeTruthy()
  expect(screen.getByText("orders")).toBeTruthy()
  const table = screen.getByRole("table", { name: "orders" })
  expect(within(table).getByText("Default value")).toBeTruthy()
  expect(within(table).getByText("PRI")).toBeTruthy()
  expect(within(table).getByText("NULL").tagName).toBe("EM")
  expect(within(table).getByText("auto_increment")).toBeTruthy()
})

it("shows the full SQL and navigates only within the stored page, without interpreting HTML", () => {
  const rows = Array.from({ length: 11 }, (_, index) => [String(index), "<img src=x>"])
  const page = { columns: ["id", "description"], rows, offset: 20, next_offset: 31, has_more: true, truncated: true }
  render(<ToolCall block={{ kind: "tool_call", toolCallId: "call", messageId: "message",
    name: "mysql_query", status: "completed", args: { sql }, output: { content: JSON.stringify(page) } }} />)
  expect(screen.getByText(sql.replace("\n", " ").slice(0, 50) + "…")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Run SQL query Completed" }))
  expect(screen.getByText((_, element) => element?.tagName === "PRE" && element.textContent === sql)).toBeTruthy()
  expect(screen.getByText("Rows 21–30")).toBeTruthy()
  expect(screen.getByText("More results at offset 31")).toBeTruthy()
  expect(screen.getByText("Some values were shortened or omitted.")).toBeTruthy()
  expect(screen.queryByRole("img")).toBeNull()
  expect(screen.getAllByText("<img src=x>")).toHaveLength(10)
  fireEvent.click(screen.getByRole("button", { name: "Next page" }))
  expect(screen.getByText("Rows 31–31")).toBeTruthy()
  expect(screen.getByRole("cell", { name: "10" })).toBeTruthy()
  expect(screen.getByRole("button", { name: "Next page" }).hasAttribute("disabled")).toBe(true)
  fireEvent.click(screen.getByRole("button", { name: "Previous page" }))
  expect(screen.getByRole("cell", { name: "0" })).toBeTruthy()
})

it("localizes an empty table list", async () => {
  await i18n.changeLanguage("zh-CN")
  open("mysql_list_tables", {}, { ...empty, columns: ["TABLE_NAME", "TABLE_TYPE", "TABLE_COMMENT"] })
  expect(screen.getByRole("button", { name: "列出数据库表 已完成" })).toBeTruthy()
  expect(screen.getByText("没有可查看的表")).toBeTruthy()
})

it("shows an empty result for a successful query", () => {
  open("mysql_query", { query: "SELECT id FROM orders" }, { ...empty, columns: ["id"] })
  expect(screen.getByText("No rows returned")).toBeTruthy()
})

it("retains malformed or inconsistent receipts without a fabricated table", () => {
  open("mysql_query", { sql }, { ...empty, columns: ["id"], rows: [["1", "2"]] })
  expect(screen.getByText("Output")).toBeTruthy()
  expect(screen.queryByRole("table")).toBeNull()
})

it.each(["running", "error", "cancelled"])("never promotes %s output to a result", (status) => {
  render(<ToolCall event={{ name: "mysql_query", args: { sql }, status,
    output: { ...empty, columns: ["id"], rows: [["1"]] }, error: status === "error" ? "Denied" : undefined }} />)
  fireEvent.click(screen.getByRole("button"))
  expect(screen.queryByRole("table")).toBeNull()
  if (status === "error") expect(screen.getByText("Denied")).toBeTruthy()
})
