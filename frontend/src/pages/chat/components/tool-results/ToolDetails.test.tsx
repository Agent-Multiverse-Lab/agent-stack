import documentIcon from "@/assets/material-icons/document.svg"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, expect, it, vi } from "vitest"
import i18n from "@/i18n"
import { ToolCall } from "../ToolCall"

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  void i18n.changeLanguage("en")
})

function open(name: string, output: unknown, args: unknown = {}) {
  const view = render(<ToolCall event={{ name, args, output, status: "completed", error: null }} />)
  fireEvent.click(screen.getByRole("button"))
  return view
}

it("shows Deep Agents directory paths, including quoted names, and retains the receipt", async () => {
  await i18n.changeLanguage("zh-CN")
  const paths = String.raw`['/workspace/src/', "/workspace/it's.txt", '/workspace/ab\\cd.py', '/workspace/a,b.txt']`
  open("ls", { content: paths, status: "success" }, { path: "/workspace" })
  expect(screen.getByAltText("文件夹")).toBeTruthy()
  expect(screen.getByText("/workspace/it's.txt")).toBeTruthy()
  expect(screen.getByText("/workspace/ab\\cd.py")).toBeTruthy()
  expect(screen.getByText("/workspace/a,b.txt")).toBeTruthy()
  expect(screen.queryByText(paths)).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "查看详情" }))
  expect(screen.getByText(paths)).toBeTruthy()
  expect(screen.queryByText("错误")).toBeNull()
})

it("pages long glob results without dropping the last match", () => {
  open("glob", Array.from({ length: 51 }, (_, i) => `/workspace/${i}.md`), { pattern: "*.md" })
  expect(screen.getByText("*.md")).toBeTruthy()
  expect(screen.getAllByRole("listitem")).toHaveLength(50)
  fireEvent.click(screen.getByRole("button", { name: "Load more" }))
  expect(screen.getByText("/workspace/50.md")).toBeTruthy()
})

it.each([
  ["ls", "[]", "This folder is empty"],
  ["glob", [], "No matching files"],
  ["grep", "No matches found", "No matching files"],
  ["read_file", "     1\tSystem reminder: File exists but has empty contents", "This file is empty"],
  ["web_search", { results: [] }, "No items found"],
  ["knowledge_search", { hits: [] }, "No matching chunks"],
])("shows an empty state for %s", (name, output, label) => {
  open(name, output)
  expect(screen.getByText(label)).toBeTruthy()
})

it.each([
  ["files_with_matches", "/workspace/a:b\n/workspace/y", "/workspace/y"],
  ["content", "/workspace/a:b:\n  9: text: a\n  11: mark", "9: text: a 11: mark"],
  ["count", "/workspace/a:b: 12", "12"],
])("renders grep %s with colons inside file names", (mode, value, expected) => {
  open("grep", value, { pattern: "test", output_mode: mode })
  expect(screen.getByText("/workspace/a:b")).toBeTruthy()
  expect(screen.getByText(expected)).toBeTruthy()
})

it("keeps read line numbers and code apart, never interpreting HTML", () => {
  const { container } = open("read_file", "     8\t<img src=x>\n   8.1\t  more\n     9\tend", { file_path: "/demo" })
  expect(screen.getByText("8 8.1 9")).toBeTruthy()
  expect(screen.getByText("<img src=x> more end").textContent).toContain("\n  more")
  expect(container.querySelector("img")).toBeNull()
})

it("describes binary reads without mounting media or decoding data", () => {
  const { container } = open("read_file", [{ type: "image", base64: "abc", mime_type: "image/png" }])
  expect(screen.getByText(/image\/png/)).toBeTruthy()
  expect(container.querySelector("img")).toBeNull()
  expect(container.textContent).not.toContain("abc")
})

it("presents file writes and replacement text literally", () => {
  const write = open("write_file", "Updated file /a", { file_path: "/a", content: "<script>alert(1)</script>" })
  expect(screen.getByText("<script>alert(1)</script>")).toBeTruthy()
  expect(write.container.querySelector("script")).toBeNull()
  write.unmount()
  open("edit_file", "Successfully replaced 1 instance(s) of the string in '/a'", {
    file_path: "/a", old_string: "one\ntwo", new_string: "three",
  })
  expect(screen.getByText("− one − two")).toBeTruthy()
  expect(screen.getByText("+ three")).toBeTruthy()
})

it("preserves progress and distinguishes a failed process from a completed tool", () => {
  const block = { kind: "tool_call", toolCallId: "c", messageId: "m", name: "execute",
    args: '{"command":"exit 2"}', progress: "working" } as const
  const view = render(<ToolCall block={{ ...block, status: "running" }} />)
  fireEvent.click(screen.getByRole("button", { name: "Execute command In progress" }))
  view.rerender(<ToolCall block={{ ...block, status: "completed",
    output: "err\n[Command failed with exit code 2]\n[Output was truncated due to size limits]" }} />)
  expect(screen.getByText("working")).toBeTruthy()
  expect(screen.getByText("Execution failed (2)")).toBeTruthy()
  expect(screen.getByText("$ exit 2")).toBeTruthy()
  expect(screen.getByText(/exit code 2.*truncated/).className).toContain("text-destructive")
  expect(screen.getByText("err")).toBeTruthy()
})

it("displays the returned number verbatim instead of evaluating an expression", () => {
  open("calculator", { content: [{ type: "text", text: "9007199254740993" }] }, { a: 2, b: 3 })
  expect(screen.getByText("2 + 3 =")).toBeTruthy()
  expect(screen.getByText("9007199254740993")).toBeTruthy()
})

it("shows knowledge hits, choices, scores and business errors from recorded payloads only", () => {
  const fetch = vi.fn()
  vi.stubGlobal("fetch", fetch)
  const hits = open("knowledge_search", { content: [{ type: "text", text: JSON.stringify({
    kb_id: "kb1", hits: [{ file_name: "Guide.pdf", chunk_index: 0, content: "excerpt", score: 0,
      rerank_score: 0.9, source: { start_line: 2, end_line: 4 } }],
  }) }] }, { query: "lookup" })
  for (const label of ["Guide.pdf", "Chunk 1", "L2–4", "Similarity 0.000", "Rerank score 0.900", "excerpt"]) {
    expect(screen.getByText(label)).toBeTruthy()
  }
  hits.unmount()
  const choices = open("knowledge_search", { available_bases: { kb2: "Docs" }, message: "Choose a base" })
  expect(screen.getByText("kb2")).toBeTruthy()
  expect(screen.getByText("Choose a base")).toBeTruthy()
  choices.unmount()
  open("knowledge_search", '{"error":"denied"}')
  expect(screen.getByRole("alert").textContent).toBe("denied")
  expect(fetch).not.toHaveBeenCalled()
})

it("shows web snippets and finite relevance scores, including zero", () => {
  open("web_search", { results: [
    { title: "A", snippet: "Short result", content: "Long text", score: 0, score_max: 5 },
    { title: "B", relevant_content: "Another result", score: Number.NaN },
    { title: "C", content: "Third result", score: 0.125, score_max: 0 },
  ] })
  expect(screen.getByText("Short result")).toBeTruthy()
  expect(screen.queryByText("Long text")).toBeNull()
  expect(screen.getByText("Another result")).toBeTruthy()
  expect(screen.getByText("Relevance 0.00 / 5")).toBeTruthy()
  expect(screen.getByText("Relevance 0.13")).toBeTruthy()
  expect(screen.getAllByText(/^Relevance /)).toHaveLength(2)
})

it("only links safe web sources and never mounts images, iframes or HTML", () => {
  const fetch = vi.fn()
  vi.stubGlobal("fetch", fetch)
  const results = [
    { title: "OK", url: "https://example.org/page", content: "![image](https://example.org/x)" },
    { title: "Unsafe", url: "javascript:alert(1)", content: "<iframe src='https://example.org'/>" },
    { title: "Private", url: "https://a:b@example.org", content: "snippet" },
  ]
  const { container } = open("web_search", { artifact: { structured_content: { results } }, content: "fallback" })
  expect(screen.getAllByRole("link")).toHaveLength(1)
  expect(screen.getByRole("link").getAttribute("href")).toBe("https://example.org/page")
  expect(screen.getByRole("link").getAttribute("rel")).toContain("noreferrer")
  expect(screen.getByText("Unsafe")).toBeTruthy()
  expect(container.querySelector("img,iframe,script")).toBeNull()
  expect(fetch).not.toHaveBeenCalled()
})

it.each([
  ["ls", "['/a', alert(1)]"],
  ["ls", "['/a'] + ['/b']"],
  ["grep", "Error: permission denied"],
  ["web_search", '{"results":[null]}'],
  ["knowledge_search", '{"hits":'],
  ["constructor", "unknown tool"],
  ["calculator", "1 + alert(1)"],
])("keeps unrecognized %s receipts as plain text", (name, output) => {
  open(name, output)
  expect(screen.getByText(output).tagName).toBe("PRE")
  expect(screen.queryByRole("button", { name: "View details" })).toBeNull()
})

it("does not promote partial results on failed calls", () => {
  render(<ToolCall event={{ name: "web_search", status: "error", error: "timeout",
    output: { results: [{ title: "Partial", url: "https://example.org" }] } }} />)
  fireEvent.click(screen.getByRole("button"))
  expect(screen.getByText("timeout")).toBeTruthy()
  expect(screen.queryByRole("link")).toBeNull()
})

it("shows the requested one-based range and skill name in a collapsed header", () => {
  render(<ToolCall event={{ name: "read_file", status: "running",
    args: { file_path: "/skill/analysis/SKILL.md", offset: 5, limit: 8 } }} />)
  expect(screen.getByText("Skill · analysis · L6–13")).toBeTruthy()
})

it("preserves the title and URL on a direct web_fetch payload", () => {
  open("web_fetch", { title: "Doc", url: "https://example.org/file", content: "Page text" })
  expect(screen.getByRole("link").getAttribute("href")).toBe("https://example.org/file")
  expect(screen.getByText("Page text")).toBeTruthy()
})

it("shows a direct search error even when the tool itself completed", () => {
  open("knowledge_search", { error: "No access" })
  expect(screen.getByRole("alert").textContent).toBe("No access")
})

it("keeps truncated path results with their warning and a local file icon", () => {
  const { container } = open("glob", "['/x.__proto__', '... [results truncated, try being more specific with your parameters]']")
  expect(screen.getByText(/results truncated/)).toBeTruthy()
  expect(screen.getByText("/x.__proto__")).toBeTruthy()
  expect(container.querySelector("img")?.getAttribute("src")).toBe(documentIcon)
})

it("keeps command error text with its successful exit receipt", () => {
  open("execute", "Error: example\n[Command succeeded with exit code 0]", { command: "echo 'Error: example'" })
  expect(screen.getByText("Error: example")).toBeTruthy()
  expect(screen.getByText("[Command succeeded with exit code 0]")).toBeTruthy()
})

it("shows one copy of an audited error also present in the output", () => {
  render(<ToolCall event={{ name: "write_file", status: "error", output: "denied", error: "denied" }} />)
  fireEvent.click(screen.getByRole("button"))
  expect(screen.getByText("denied").className).toContain("text-destructive")
})
