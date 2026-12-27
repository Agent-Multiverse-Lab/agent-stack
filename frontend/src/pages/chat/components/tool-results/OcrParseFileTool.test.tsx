import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, expect, it, vi } from "vitest"
import i18n from "@/i18n"
import { ToolCall } from "../ToolCall"

const args = { file_path: "/workspace/uploads/page.png" }
const result = {
  source_path: args.file_path, parsed_path: "/workspace/outputs/ocr/page_1/document.md",
  ocr_engine: "rapid_ocr", preview: "<img src=x>\n[link](https://example.org)", char_count: 1450, truncated: true,
}
const event = { name: "ocr_parse_file", status: "completed", args }

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  void i18n.changeLanguage("en")
})

it("renders the final OCR receipt as text and keeps the raw output available", async () => {
  await i18n.changeLanguage("zh-CN")
  const fetch = vi.fn()
  vi.stubGlobal("fetch", fetch)
  const output = { status: "success", content: JSON.stringify(result) }
  const view = render(<ToolCall event={{ ...event, output }} />)
  expect(screen.getByText("page.png · rapid_ocr")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "OCR 识别 已完成" }))
  expect(screen.getByText(result.source_path)).toBeTruthy()
  expect(screen.getByText("结果文件")).toBeTruthy()
  expect(screen.getByText(result.parsed_path)).toBeTruthy()
  expect(screen.getByText("1450")).toBeTruthy()
  expect(screen.getByText(/预览已截断/)).toBeTruthy()
  expect(screen.getByText(/<img src=x>/).textContent).toBe(result.preview)
  expect(view.container.querySelector("img, a, iframe")).toBeNull()
  expect(screen.queryByText(output.content)).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "查看详情" }))
  expect(screen.getByText(output.content)).toBeTruthy()
  expect(fetch).not.toHaveBeenCalled()
})

it("updates an open live call and shows a zero count for empty OCR output", () => {
  const block = {
    kind: "tool_call", messageId: "m", toolCallId: "c", name: event.name, args: JSON.stringify(args),
  } as const
  const view = render(<ToolCall block={{ ...block, status: "running" }} />)
  expect(screen.getByText("page.png")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "OCR recognition In progress" }))
  expect(screen.queryByText("Result file")).toBeNull()
  const empty = { ...result, source_path: undefined, char_count: 0, preview: "", truncated: false }
  const output = { content: [{ type: "text", text: JSON.stringify(empty) }] }
  view.rerender(<ToolCall block={{ ...block, status: "completed", output }} />)
  expect(screen.getByText("page.png · rapid_ocr")).toBeTruthy()
  expect(screen.getByText(args.file_path)).toBeTruthy()
  expect(screen.getByText("0")).toBeTruthy()
  expect(screen.getByText("No text was extracted.")).toBeTruthy()
  expect(screen.queryByText(/Preview truncated/)).toBeNull()
})

it("displays an errored tool message once and never promotes cancelled output", () => {
  const output = { status: "error", content: "无法读取文件" }
  const view = render(<ToolCall event={{ ...event, status: "error", output }} />)
  fireEvent.click(screen.getByRole("button", { name: "OCR recognition Failed" }))
  expect(screen.getByText(output.content).className).toContain("text-destructive")
  view.rerender(<ToolCall event={{ ...event, status: "cancelled", output: result }} />)
  expect(screen.queryByText("Result file")).toBeNull()
  expect(screen.queryByText("page.png · rapid_ocr")).toBeNull()
})

it("keeps malformed payloads in the generic detail view", () => {
  render(<ToolCall event={{ ...event, output: { ...result, char_count: -1 } }} />)
  fireEvent.click(screen.getByRole("button"))
  expect(screen.getByText(/"char_count": -1/).tagName).toBe("PRE")
  expect(screen.queryByRole("button", { name: "View details" })).toBeNull()
})

it("shows an explicit recorded error instead of a stale OCR result", () => {
  render(<ToolCall event={{ ...event, output: { ...result, error: "Denied" } }} />)
  fireEvent.click(screen.getByRole("button"))
  expect(screen.getByRole("alert").textContent).toBe("Denied")
  expect(screen.queryByText("Result file")).toBeNull()
})
