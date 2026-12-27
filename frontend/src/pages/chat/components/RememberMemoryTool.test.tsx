import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, expect, it } from "vitest"

import i18n from "@/i18n"
import { ToolCall } from "./ToolCall"

afterEach(() => { cleanup(); void i18n.changeLanguage("en") })

const receipt = { status: "updated", path: "/agents/MEMORY.md", start_line: 4, end_line: 5, size: 87 }
const event = { name: "remember_memory", args: { content: "short\n  answers" }, status: "completed" }

it("shows live pending, appended and duplicate receipts without expanding debug details", () => {
  const { rerender } = render(<ToolCall event={{ ...event, status: "running" }} />)
  expect(screen.getByRole("button", { name: "Update memory In progress" })).toBeTruthy()
  expect(screen.getByText("short answers")).toBeTruthy()
  rerender(<ToolCall event={{ ...event, output: { status: "success", content: JSON.stringify(receipt) } }} />)
  expect(screen.getByText("Memory appended")).toBeTruthy()
  expect(screen.getByText("L4–5")).toBeTruthy()
  expect(screen.getByText("/agents/MEMORY.md · Lines 4–5 · 87 B")).toBeTruthy()
  rerender(<ToolCall event={{ ...event, output: { ...receipt, end_line: 4, status: "unchanged" } }} />)
  expect(screen.getByText("Already remembered. No changes made.")).toBeTruthy()
  expect(screen.getByText("L4")).toBeTruthy()
  expect(screen.queryByText("Output")).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Update memory Completed" }))
  expect(screen.getByText("Arguments")).toBeTruthy()
  expect(screen.getByText("Output")).toBeTruthy()
})

it("restores a localized correction from history and bounds the preview", async () => {
  await i18n.changeLanguage("zh-CN")
  render(<ToolCall block={{
    kind: "tool_call", messageId: "message", toolCallId: "tool", name: event.name,
    args: { content: "长".repeat(65), replaces: "原文" }, status: "completed",
    output: [{ type: "text", text: JSON.stringify(receipt) }],
  }} />)
  expect(screen.getByText("长".repeat(60) + "…")).toBeTruthy()
  expect(screen.getByText("纠正")).toBeTruthy()
  expect(screen.getByText("记忆已纠正")).toBeTruthy()
  expect(screen.getByText("/agents/MEMORY.md · 第 4–5 行 · 87 B")).toBeTruthy()
})

it("never reports success for a denied, interrupted or malformed result", () => {
  const { rerender } = render(<ToolCall event={{ ...event, output: { content: JSON.stringify({
    status: "error", error: "<img src=x> denied",
  }) } }} />)
  expect(screen.getByText("Memory update failed · <img src=x> denied")).toBeTruthy()
  expect(screen.queryByRole("img")).toBeNull()
  expect(screen.getByRole("button", { name: "Update memory Failed" })).toBeTruthy()
  rerender(<ToolCall event={{ ...event, output: { status: "error", content: "denied" } }} />)
  expect(screen.getByText("Memory update failed · denied")).toBeTruthy()
  rerender(<ToolCall event={{ ...event, status: "cancelled", output: receipt }} />)
  expect(screen.getByText("Cancelled")).toBeTruthy()
  expect(screen.queryByText("Memory appended")).toBeNull()
  rerender(<ToolCall event={{ ...event, output: "invalid" }} />)
  expect(screen.getByText("Memory update not confirmed")).toBeTruthy()
})
