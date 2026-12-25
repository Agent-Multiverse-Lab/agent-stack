import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, expect, it, vi } from "vitest"

import type { CooperationSession } from "@/api/cooperation"
import i18n from "@/i18n"
import type { ChatMessage } from "../types"
import { AgentSessionMessages } from "./AgentSessionMessages"
import { CooperationToolProvider } from "./CooperationTool"
import { ToolCall } from "./ToolCall"

afterEach(() => {
  cleanup()
  void i18n.changeLanguage("en")
})

const session: CooperationSession = {
  thread_id: "writer-id", title: "Writer", name: "writer", path: "/root/writer", parent_thread_id: "root",
  agent_id: "agent", turn_id: "writer-turn", run_id: "run", status: "running", waiting_for: null,
  queue_paused: false, has_pending_input: false, pending_interaction: null,
}

function tool(name: string, args: unknown, output?: unknown, runId = "run"): ChatMessage {
  return { type: "ai", payload: { type: "tool", event: {
    type: "tool_call", name, args, output, run_id: runId, thread_id: "root", tool_call_id: name,
    status: output === undefined ? "running" : "completed",
  } } }
}

function transcript(messages: ChatMessage[], onOpen: (id: string) => void) {
  return (
    <CooperationToolProvider sessions={[session]} onOpen={onOpen}>
      <AgentSessionMessages messages={messages} currentRunId="run" active waiting={false} threadId="root" status="running" />
    </CooperationToolProvider>
  )
}

const button = (name: string) => screen.getByRole("button", { name })

it("waits for a real create receipt and keeps detail expansion independent of session navigation", () => {
  const open = vi.fn()
  const args = { name: "writer", description: "Draft the release notes" }
  const view = render(transcript([tool("create_session", args)], open))
  expect(screen.queryByRole("button", { name: /Open session/ })).toBeNull()
  fireEvent.click(button("Start collaboration In progress"))
  expect(screen.getByText(/Draft the release notes/)).toBeTruthy()
  const output = { content: JSON.stringify({ thread_id: "other-writer", name: "writer", input_id: "input" }) }
  view.rerender(transcript([tool("create_session", args, output)], open))
  fireEvent.click(button("Open session writer"))
  expect(open).toHaveBeenCalledExactlyOnceWith("other-writer")
  expect(button("Start collaboration Completed").getAttribute("aria-expanded")).toBe("true")
})

it("links a live wait to exact inputs from another run, even when the earlier process is collapsed", () => {
  const open = vi.fn()
  const receipt = { thread_id: "external", name: "Reviewer", input_id: "i", turn_id: "t" }
  const created = tool("submit_input", {}, JSON.stringify(receipt), "previous")
  const waiting = tool("wait_inputs", { input_ids: ["i", "i", "unknown"] })
  const view = render(transcript([created, waiting], open))
  expect(button("Wait for tasks Waiting")).toBeTruthy()
  fireEvent.click(button("Open session Reviewer"))
  expect(open).toHaveBeenCalledExactlyOnceWith("external")
  view.rerender(transcript([waiting], open))
  expect(screen.queryByRole("button", { name: /Open session/ })).toBeNull()
})

it("displays mixed task outcomes and timeout without treating a task error as a tool failure", () => {
  const open = vi.fn()
  render(transcript([tool("wait_inputs", {}, { results: [
    { thread_id: "writer-id", status: "completed" },
    { thread_id: "writer-id", status: "failed" },
    { thread_id: "other", name: "Audit", status: "queued" },
  ], wait_timed_out: true })], open))
  expect(button("Wait for tasks Wait timed out")).toBeTruthy()
  expect(button("Open session Writer").textContent).toContain("Failed")
  expect(button("Open session Audit").textContent).toContain("Queued")
  fireEvent.click(button("Open session Audit"))
  expect(open).toHaveBeenCalledExactlyOnceWith("other")
})

it("resolves exact paths, event senders and turn IDs without assuming short names are unique", () => {
  const open = vi.fn()
  render(transcript([
    tool("send_message", { target: "writer" }),
    tool("wait_sessions", { targets: ["/root/writer", "writer-id"] }, {
      updates: [{ sender_thread_id: "sender" }, { sender_thread_id: "sender" }],
    }),
    tool("cancel_turn", { turn_id: "writer-turn" }),
  ], open))
  fireEvent.click(button("Open session sender"))
  const targets = screen.getAllByRole("button", { name: "Open session Writer" })
  expect(targets).toHaveLength(2)
  fireEvent.click(targets[1])
  expect(open.mock.calls).toEqual([["sender"], ["writer-id"]])
})

it("keeps long session directories compact and makes every target accessible in Chinese", async () => {
  await i18n.changeLanguage("zh-CN")
  const open = vi.fn()
  const rows = [1, 2, 3, 4, 5].map((n) => ({ thread_id: "s" + n, title: "资料" + n }))
  render(transcript([tool("list_sessions", {}, [{ type: "text", text: JSON.stringify(rows) }])], open))
  expect(screen.getByText("5 个会话")).toBeTruthy()
  expect(screen.queryByRole("button", { name: "打开会话 资料5" })).toBeNull()
  fireEvent.click(button("再显示 2 个"))
  fireEvent.click(button("打开会话 资料5"))
  expect(open).toHaveBeenCalledExactlyOnceWith("s5")
  fireEvent.click(button("收起会话"))
  expect(button("再显示 2 个")).toBeTruthy()
})

it("distinguishes a suspended live wait from an interrupted historical call in another run", () => {
  const current = { ...session, status: "waiting", waiting_for: "cooperation" }
  render(
    <CooperationToolProvider sessions={[current]} onOpen={vi.fn()}>
      <ToolCall event={{ name: "wait_inputs", run_id: "run", status: "interrupted" }} />
      <ToolCall event={{ name: "wait_inputs", run_id: "old", status: "interrupted" }} />
    </CooperationToolProvider>,
  )
  expect(button("Wait for tasks Waiting")).toBeTruthy()
  expect(button("Wait for tasks Interrupted")).toBeTruthy()
})

it("keeps failed and malformed tool output inspectable without trusting it for links", () => {
  render(
    <CooperationToolProvider sessions={[session]} onOpen={vi.fn()}>
      <ToolCall event={{ name: "get_result", status: "error", output: '{"thread_id":"writer-id"}', error: "Denied" }} />
      <ToolCall event={{ name: "send_task", status: "completed", output: { thread_id: "../outside" } }} />
      <ToolCall event={{ name: "create_session", status: "completed", output: "{" }} />
      <ToolCall event={{ name: "mcp_external", status: "completed", output: { thread_id: "writer-id" } }} />
    </CooperationToolProvider>,
  )
  expect(screen.queryByRole("button", { name: /Open session/ })).toBeNull()
  fireEvent.click(button("Check task Failed"))
  expect(screen.getByText("Denied")).toBeTruthy()
  expect(button("mcp_external Completed")).toBeTruthy()
})
