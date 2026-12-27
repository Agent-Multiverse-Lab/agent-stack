import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, expect, it, vi } from "vitest"

import i18n from "@/i18n"
import type { ChatMessage } from "../types"
import { AgentSessionMessages } from "./AgentSessionMessages"
import { CooperationToolProvider } from "./CooperationTool"
import { ToolCall } from "./ToolCall"

afterEach(() => {
  cleanup()
  void i18n.changeLanguage("en")
})

const search = "search_thread_messages"
const read = "read_thread_messages"

it("preserves hook order when the streamed call name arrives or changes", () => {
  const pending = { type: "tool_call", tool_call_id: "stream", status: "running" }
  const view = render(<ToolCall event={pending} />)
  expect(screen.getByRole("button", { name: "Tool In progress" })).toBeTruthy()
  view.rerender(<ToolCall event={{ ...pending, name: search, args: { query: "deploy" } }} />)
  expect(screen.getByText("Search past messages")).toBeTruthy()
  expect(screen.getByText("deploy")).toBeTruthy()
  view.rerender(<ToolCall event={{ ...pending, name: read, status: "completed", output: {
    messages: [{ content: "private" }], title: "Plan",
  } }} />)
  expect(screen.getByText("Read past messages")).toBeTruthy()
  expect(view.container.innerHTML).not.toMatch(/private|deploy/)
  view.rerender(<ToolCall event={{ ...pending, name: "calculator" }} />)
  expect(screen.getByRole("button", { name: "Calculate In progress" })).toBeTruthy()
})

it("shows just the query and hit count as a live tool becomes a recorded search", async () => {
  await i18n.changeLanguage("zh-CN")
  const block = {
    kind: "tool_call", toolCallId: "lookup", messageId: "m", name: search,
    args: '{"query":"部署","other":"private"}', progress: "private",
  } as const
  const view = render(<ToolCall block={{ ...block, status: "running" }} />)
  expect(screen.getByText("搜索历史消息")).toBeTruthy()
  expect(screen.getByText("部署")).toBeTruthy()
  expect(screen.getByText("进行中")).toBeTruthy()
  expect(view.container.innerHTML).not.toContain("private")
  view.rerender(<ToolCall block={{ ...block, status: "completed", output: JSON.stringify({
    items: [{ title: "private title", content: "private body" }, { thread_id: "private id" }],
  }) }} />)
  expect(screen.getByText("2 条消息")).toBeTruthy()
  expect(screen.queryByRole("button")).toBeNull()
  expect(view.container.innerHTML).not.toContain("private")
  view.rerender(<ToolCall event={{ name: search, args: { query: "部署" }, output: { items: [] }, status: "completed" }} />)
  expect(screen.getByText("0 条消息")).toBeTruthy()
})

it("opens only a matching successful receipt through existing session navigation", () => {
  const onOpen = vi.fn()
  const event = {
    name: read, type: "tool_call", run_id: "run", tool_call_id: "call", thread_id: "root",
    args: { thread_id: "history", include_tools: true }, status: "completed",
    output: { status: "success", content: JSON.stringify({
      thread_id: "history", title: "Design", messages: [{ content: "private message" }],
      tool_calls: [{ input: "private tool", output: "private result" }], truncated: true,
    }) },
  }
  const message: ChatMessage = { type: "ai", payload: { type: "tool", event } }
  const view = render(
    <CooperationToolProvider sessions={[]} onOpen={onOpen}>
      <AgentSessionMessages messages={[message]} currentRunId="run" active waiting={false} threadId="root" status="running" />
    </CooperationToolProvider>,
  )
  expect(screen.getByText("Read past messages")).toBeTruthy()
  expect(screen.getByText("1 message")).toBeTruthy()
  expect(screen.getByText("This preview is truncated.")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Open session Design" }))
  expect(onOpen).toHaveBeenCalledExactlyOnceWith("history")
  expect(view.container.innerHTML).not.toMatch(/private|include_tools|tool_calls/)
})

it.each([
  ["pending", "In progress"], ["cancelled", "Cancelled"], ["interrupted", "Interrupted"],
  ["stopped", "Stopped"], ["error", "Failed"],
])("does not expose stale content or link for %s calls", (status, label) => {
  const view = render(
    <CooperationToolProvider sessions={[]} onOpen={vi.fn()}>
      <ToolCall event={{ name: read, status, args: { thread_id: "id" },
        error: "private error", output: { title: "private title", thread_id: "id", messages: [] } }} />
    </CooperationToolProvider>,
  )
  expect(screen.getByText(label)).toBeTruthy()
  expect(screen.queryByRole("button")).toBeNull()
  expect(view.container.innerHTML).not.toContain("private")
})

it("handles text blocks, malformed receipts, error wrappers and unsafe or mismatched targets", () => {
  const transcript = (output: unknown, id = "id") => (
    <CooperationToolProvider sessions={[]} onOpen={vi.fn()}>
      <ToolCall event={{ name: read, status: "completed", args: { thread_id: id }, output }} />
    </CooperationToolProvider>
  )
  const view = render(transcript([{ type: "text", text: '{"messages":[],"title":"Empty"}' }]))
  expect(screen.getByText("0 messages")).toBeTruthy()
  for (const output of ["private error", { status: "error", content: '{"messages":[],"title":"private"}' },
    { error: "private", messages: [] }, { messages: "private" }]) {
    view.rerender(transcript(output))
    expect(screen.getByText("Failed")).toBeTruthy()
    expect(view.container.innerHTML).not.toContain("private")
    expect(screen.queryByRole("button")).toBeNull()
  }
  for (const id of ["id", "../escape"]) {
    view.rerender(transcript({ title: "Empty", thread_id: "../escape", messages: [] }, id))
    expect(screen.queryByRole("button")).toBeNull()
  }
  view.rerender(transcript({ title: "private title", thread_id: "other", messages: [] }))
  expect(screen.queryByRole("button")).toBeNull()
  expect(view.container.innerHTML).not.toContain("private")
})
