import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, expect, it } from "vitest"
import { ToolCall } from "../ToolCall"

afterEach(cleanup)

function open(name: string, output: unknown, args: Record<string, unknown> = {}) {
  render(<ToolCall event={{ name, args, output, status: "completed", error: null }} />)
  fireEvent.click(screen.getByRole("button"))
}

it("lists selected knowledge bases with their business identifiers", () => {
  open("list_kbs", { knowledge_bases: [{ kb_id: "kb-1", name: "Finance" }], has_more: true })
  expect(screen.getByText("List selected knowledge bases")).toBeTruthy()
  expect(screen.getByText("Finance")).toBeTruthy()
  expect(screen.getByText("kb-1")).toBeTruthy()
  expect(screen.getByText("More results available")).toBeTruthy()
})

it("shows matched file names and preserves the original tool message", () => {
  const payload = JSON.stringify({ files: [{ file_id: "file-1", file_name: "Rates.md" }], kb_id: "kb-1" })
  open("search_file", { content: payload }, { kb_id: "kb-1", query: "rates" })
  expect(screen.getByText("Rates.md")).toBeTruthy()
  expect(screen.getByText("file-1")).toBeTruthy()
  expect(screen.queryByText(payload)).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "View details" }))
  expect(screen.getByText(payload)).toBeTruthy()
})

it.each(["find_kb_document", "open_kb_document"])("renders %s as inert numbered text with continuation", (name) => {
  const payload = {
    kb_id: "kb-1", file_id: "file-1", file_name: "Rates.md", revision: 3,
    lines: [{ line: 12, column: 3, text: "<img src=x> [url](https://example.org)", truncated: true }],
    has_more: true, next_line: 13, next_column: 1,
  }
  open(name, { content: [{ type: "text", text: JSON.stringify(payload) }] })
  expect(screen.getByText("Rates.md")).toBeTruthy()
  expect(screen.getByText("L12:3")).toBeTruthy()
  expect(screen.getByText("…<img src=x> [url](https://example.org)…")).toBeTruthy()
  expect(screen.getByText("Resume at line 13, column 1")).toBeTruthy()
  expect(screen.queryByRole("link")).toBeNull()
  expect(screen.queryByRole("img")).toBeNull()
})

it("surfaces a permission denial without a success listing", () => {
  open("search_file", { error: "No access" })
  expect(screen.getByRole("alert").textContent).toBe("No access")
  expect(screen.queryByRole("list")).toBeNull()
})

it("falls back to the raw receipt when a document position is invalid", () => {
  open("open_kb_document", { file_name: "Rates.md", lines: [{ line: -1, column: 1, text: "invalid" }] })
  expect(screen.getByText("Output")).toBeTruthy()
  expect(screen.queryByRole("button", { name: "View details" })).toBeNull()
})
