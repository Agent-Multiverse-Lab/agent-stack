import { afterEach, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react"
import type { ThreadMessageResponse } from "@/api/thread"
import { toChatMessages } from "../../hooks/useThread"
import { AgentSessionMessages } from "../AgentSessionMessages"
import { inspectMessages } from "../../message-inspection"

afterEach(() => { cleanup(); vi.restoreAllMocks() })
const props = { threadId: "thread", currentRunId: null, status: null, active: false, waiting: false }
const start = "2026-12-27T03:00:00Z"
const end = "2026-12-27T03:00:02Z"
const run = {
  run_id: "a", run_type: "chat", created_by_run_id: null, status: "completed", model_spec: "local:test",
  started_at: start, finished_at: end, metadata: { key: "private" },
}
const usage = { input_tokens: 8, output_tokens: 2, total_tokens: 10, cache_read_tokens: 4, reasoning_tokens: 1, secret: "private" }
function history(fields: Partial<ThreadMessageResponse>) {
  return toChatMessages({
    role: "assistant", message_type: "text", message_id: 1, status: "completed", content: "Saved answer",
    request_id: null, run, attachments: [], image_content: null, created_at: start, updated_at: end,
    ...fields,
  })
}

it("keeps silent model operations, counts split messages once and copies only safe records", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } })
  const messages = [
    ...history({ content: "", message_type: "model_audit", is_model_operation: true, usage, duration_ms: 0 }),
    ...history({ message_id: 2, role: "tool", message_type: "tool_audit", content: "private",
      execution_status: "failed", duration_ms: 150, tool_calls: [{
        tool_call_id: "c", name: "read_file", args: { token: "private" }, output: "private", error: "private", status: "error",
      }] }),
    ...history({ message_id: 3, reasoning_content: "private", is_model_operation: true, usage, started_at: start, finished_at: end, duration_ms: 321 }),
  ]
  render(<AgentSessionMessages {...props} messages={messages} />)
  expect(screen.getByText("Saved answer")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: /Message details/ }))
  expect(screen.getByText("321 ms")).toBeTruthy()
  expect(screen.getByText("0 ms")).toBeTruthy()
  expect(screen.getAllByText("Cache hits 50%")).toHaveLength(2)
  expect(screen.getByRole("img", { name: "Input 16 · Output 4" })).toBeTruthy()
  expect(within(screen.getByRole("list")).getAllByRole("listitem")).toHaveLength(3)
  fireEvent.click(screen.getByRole("button", { name: "Copy visible records" }))
  expect(await screen.findByText("Details copied")).toBeTruthy()
  expect(writeText.mock.calls[0][0]).not.toContain("private")
  expect(writeText.mock.calls[0][0]).not.toContain("Saved answer")
  fireEvent.click(screen.getByRole("button", { name: "Failed" }))
  expect(screen.getAllByRole("listitem")).toHaveLength(1)
  fireEvent.click(screen.getByRole("button", { name: "Copy record 2" }))
  expect(JSON.parse(writeText.mock.calls[1][0])).toMatchObject([{ id: 2, durationMs: 150, kind: "Tool" }])
  await screen.findByText("Details copied")
})

it("shows failures with no output and preserves partial answers without exposing raw errors", () => {
  const failed = { ...run, status: "failed", metadata: { failure_kind: "timeout", error: "private" } }
  const input = history({ role: "user", run: failed, content: "Please try" })
  const view = render(<AgentSessionMessages {...props} messages={input} />)
  expect(screen.getByRole("alert").textContent).toMatch(/timed out/)
  view.rerender(<AgentSessionMessages {...props} messages={[...input, ...history({ message_id: 2, run: failed })]} />)
  expect(screen.getByText("Saved answer")).toBeTruthy()
  expect(screen.getAllByRole("alert")).toHaveLength(1)
  fireEvent.click(screen.getByRole("button", { name: /Message details/ }))
  expect(screen.getByText("Usage not reported")).toBeTruthy()
  expect(view.container.textContent).not.toContain("private")
  expect(screen.queryByRole("img")).toBeNull()
})

it("separates loaded models, zero, missing and non-cache observations", () => {
  const messages = [
    ...history({ is_model_operation: true, usage }),
    ...history({ message_id: 2, is_model_operation: true, usage: { ...usage, cache_read_tokens: null } }),
    ...history({ message_id: 3, is_model_operation: true, usage: { ...usage, input_tokens: -1 } }),
    ...history({ message_id: 4, run: { ...run, run_id: "b", model_spec: "other" },
      is_model_operation: true, usage: { input_tokens: 0, output_tokens: 0, total_tokens: 0 } }),
  ]
  const { runs: inspection } = inspectMessages([...messages, ...messages], "thread")
  expect(inspection.get("a")?.summary).toMatchObject({ calls: 2, missing: 1, observedInput: 8, cache: 4, total: 20 })
  expect(inspection.get("a")?.loaded.get("other")).toMatchObject({ calls: 1, missing: 0, total: 0 })
})
