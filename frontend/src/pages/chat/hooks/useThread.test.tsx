import { afterEach, expect, it, vi } from "vitest"
import { act, cleanup, renderHook } from "@testing-library/react"

import * as threadApi from "@/api/thread"
import { useThread } from "@/pages/chat/hooks/useThread"
import { extractArtifactsFromMessages } from "@/pages/chat/artifacts"
import type { AgentRunStreamEvent } from "@/api/agent-run"
import type {
  ThreadDetailResponse,
  ThreadMessageResponse,
} from "@/api/thread"

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers() })

it("restores tasks, reasoning, failed tools and artifacts with no in-memory stream", () => {
  const { result } = renderHook(() => useThread())
  const history = [
    { message_id: 1, role: "ai", message_type: "agent_state", content: "", agent_state: {
      agent_todo: [{ content: "Read", status: "completed" }],
    } },
    { message_id: 2, role: "ai", content: "", reasoning_content: "Inspect the file." },
    { message_id: 3, role: "tool", content: "denied", tool_calls: [
      { tool_call_id: "call-1", name: "read_file", args: { path: "a" }, status: "error", output: "denied", error: "denied" },
    ] },
    { message_id: 4, role: "tool", content: "ok", tool_calls: [
      { tool_call_id: "call-2", name: "present_artifacts", args: { filepaths: ["/report.md"] }, status: "completed", output: "ok", error: null },
    ] },
    { message_id: 5, role: "ai", content: "Here is the report." },
  ].map(message => ({ ...message, run: { run_id: "run-1", status: "completed" } })) as ThreadMessageResponse[]
  act(() => result.current.setMessages(history))
  expect(result.current.state.messages.map(message => message.payload.event)).toMatchObject([
    { name: "agent_state" }, { type: "reasoning", content: "Inspect the file." },
    { type: "tool_call", status: "error", error: "denied" },
    { type: "tool_call", name: "present_artifacts" }, { content: "Here is the report." },
  ])
  expect(extractArtifactsFromMessages(result.current.state.messages)).toEqual([
    { path: "/report.md", name: "report.md", status: "generated" },
  ])
  act(() => result.current.setMessages(history))
  expect(result.current.state.messages).toHaveLength(5)
  act(() => result.current.clearRunStreamMessages("run-1"))
  expect(result.current.state.messages).toHaveLength(0)
})

const optimisticMessage = (
  content: string,
): Omit<ThreadMessageResponse, "message_id"> => ({
  role: "user",
  content,
  image_content: null,
  message_type: "text",
  status: "pending",
  request_id: null,
  run: null,
  attachments: [],
  created_at: "2026-10-20T00:00:00Z",
  updated_at: "2026-10-20T00:00:00Z",
})

const streamEvent = (type: AgentRunStreamEvent["type"], fields: Record<string, unknown> = {}): AgentRunStreamEvent => ({
  id: "event-1", scope: "agent_run", type, run_id: "run-1",
  thread_id: "thread-1", created_at: "2026-10-20T00:00:00Z", ...fields,
})

const toolEvent = (type: AgentRunStreamEvent["type"], fields: Record<string, unknown> = {}, threadId = "thread-1") =>
  streamEvent(type, { thread_id: threadId, tool_call_id: "call-1", ...fields })

const textEvent = (messageId: string, delta: string, fields: Record<string, unknown> = {}) =>
  streamEvent("agent.session.turn.output_text.delta", { message_id: messageId, delta, ...fields })

const callEvent = (fields: Record<string, unknown>) =>
  streamEvent("agent.session.turn.tool_call.added", { message_id: "assistant-1", tool_call_id: "call-1", ...fields })

it("replaces partial text with a database snapshot exactly once", () => {
  const { result } = renderHook(() => useThread())
  const snapshot = streamEvent("agent.session.turn.output_text.snapshot", { message_id: "assistant-1", text: "Hello world" })
  act(() => {
    result.current.applyRunMessageEvent(textEvent("assistant-1", "Hello"), "run-1")
    result.current.applyRunMessageEvent(snapshot, "run-1")
    result.current.applyRunMessageEvent(snapshot, "run-1")
  })
  expect(result.current.state.messages.map(message => message.payload.event)).toMatchObject([
    { content: "Hello world" },
  ])
})

it("merges streamed text and assigns distinct optimistic message ids", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(textEvent("assistant-1", "Hello"), "run-1")
    result.current.applyRunMessageEvent(textEvent("assistant-1", " world"), "run-1")
    result.current.flushStream("thread-1")
  })
  const assistant = result.current.state.messages[0]
  expect((assistant.payload.event as { content: string }).content).toBe("Hello world")

  let firstId = 0
  let secondId = 0
  act(() => {
    firstId = result.current.addOptimisticMessage(optimisticMessage("First"))
    secondId = result.current.addOptimisticMessage(optimisticMessage("Second"))
  })
  expect(firstId).toBe(-1)
  expect(secondId).toBe(-2)
  act(() => result.current.removeOptimisticMessage(firstId))
  expect(result.current.state.messages).toHaveLength(2)
  expect(result.current.state.messages[1].payload.event).toMatchObject({
    message_id: secondId,
    content: "Second",
  })
})

it("updates thread and messages independently through a retained getter", () => {
  const { result } = renderHook(() => useThread())
  const getState = result.current.getState
  act(() => {
    result.current.addOptimisticMessage(optimisticMessage("Question"))
    result.current.setThread({
      thread_id: "thread-1",
      title: "Session",
    } as ThreadDetailResponse["thread"])
  })
  expect(getState()).toMatchObject({
    thread: { thread_id: "thread-1" },
    messages: [{ payload: { event: { content: "Question" } } }],
  })

  act(() => result.current.setMessages([
    { message_id: 1, role: "user", content: "Question" },
  ] as ThreadDetailResponse["messages"]))
  expect(getState().messages).toMatchObject([
    { payload: { event: { message_id: 1 } } },
  ])

  act(() => result.current.clearThread())
  expect(getState()).toMatchObject({
    thread: null,
    messages: [{ payload: { event: { message_id: 1 } } }],
  })
  act(() => result.current.clearMessages())
  expect(getState().messages).toEqual([])
  act(() => result.current.resetThread())
  expect(getState()).toEqual({
    thread: null,
    messages: [],
    nextBeforeMessageId: null,
    loadingEarlier: false,
  })
})

it("smooths a burst before flushing the complete text", () => {
  vi.useFakeTimers()
  const { result } = renderHook(() => useThread())
  const content = "a".repeat(200)
  const event = textEvent("assistant-1", content)

  act(() => result.current.applyRunMessageEvent(event, "run-1"))
  expect((result.current.state.messages[0].payload.event as { content: string }).content).toBe("")

  act(() => vi.advanceTimersByTime(240))
  const partial = (result.current.state.messages[0].payload.event as { content: string }).content
  expect(partial.length).toBeGreaterThan(0)
  expect(partial.length).toBeLessThan(content.length)

  act(() => result.current.flushStream("thread-1"))
  expect((result.current.state.messages[0].payload.event as { content: string }).content).toBe(content)
})

it("cancels buffered child-thread text when clearing a Run for reconnect", () => {
  vi.useFakeTimers()
  const { result } = renderHook(() => useThread())
  const event = textEvent("child-message", "stale child output", { thread_id: "child-thread" })

  act(() => result.current.applyRunMessageEvent(event, "run-1"))
  expect(result.current.state.messages).toHaveLength(1)

  act(() => {
    result.current.clearRunStreamMessages("run-1")
    vi.advanceTimersByTime(1000)
  })
  expect(result.current.state.messages).toEqual([])
})

it("keeps ask_user out of ordinary tool cards throughout its lifecycle", () => {
  const { result } = renderHook(() => useThread())
  act(() => result.current.applyRunMessageEvent(callEvent({ name: "ask_user", args: { questions: [] } }), "run-1"))
  expect(result.current.state.messages).toHaveLength(0)
  act(() => {
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "ask_user" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.output.delta", { delta: "waiting" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.error", { message: "GraphInterrupt" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.finished", { output: { answer: "yes" } }), "run-1")
  })
  expect(result.current.state.messages).toHaveLength(0)
})

it("removes an unnamed placeholder when ask_user is identified without hiding another thread's tool", () => {
  const { result } = renderHook(() => useThread())
  act(() => result.current.applyRunMessageEvent(callEvent({ args: {} }), "run-1"))
  expect(result.current.state.messages).toHaveLength(1)
  act(() => {
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "ask_user" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "calculator" }, "child-1"), "run-1")
  })
  expect(result.current.state.messages).toHaveLength(1)
  expect(result.current.state.messages[0].payload.event).toMatchObject({ name: "calculator", thread_id: "child-1" })
})

it("shows tool execution immediately and merges start, progress and result into one activity", () => {
  const { result } = renderHook(() => useThread())
  act(() => result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", {
    tool_name: "calculator", input: { expression: "1 + 2" },
  }), "run-1"))
  expect(result.current.state.messages).toHaveLength(1)
  expect(result.current.state.messages[0].payload.event).toMatchObject({
    type: "tool_call", name: "calculator", status: "running", args: { expression: "1 + 2" },
  })
  act(() => {
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.output.delta", { delta: "working " }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.output.delta", { delta: "on it" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.finished", { output: { content: "3", status: "success" } }), "run-1")
  })
  expect(result.current.state.messages).toHaveLength(1)
  expect(result.current.state.messages[0].payload.event).toMatchObject({
    name: "calculator", status: "completed", output_deltas: ["working ", "on it"],
    output: { content: "3" },
  })
})

it("merges tool_call messages with their matching execution events", () => {
  const { result } = renderHook(() => useThread())
  act(() => result.current.applyRunMessageEvent(callEvent({ name: "calculator", args: { a: 1, b: 2 } }), "run-1"))
  expect(result.current.state.messages[0].payload.event).toMatchObject({ status: "pending" })
  act(() => result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "calculator" }), "run-1"))
  expect(result.current.state.messages[0].payload.event).toMatchObject({ status: "running" })
  act(() => result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.finished", { output: "3" }), "run-1"))
  expect(result.current.state.messages).toHaveLength(1)
  expect(result.current.state.messages[0].payload.event).toMatchObject({
    status: "completed", name: "calculator", args: { a: 1, b: 2 }, output: "3",
  })
})

it("keeps consecutive index-zero tool calls in separate activities", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(callEvent({ name: "first", args: { query: "agent" }, index: 0 }), "run-1")
    result.current.applyRunMessageEvent(callEvent({
      message_id: "assistant-2", tool_call_id: "call-2", name: "second", args: {}, index: 0,
    }), "run-1")
  })
  expect(result.current.state.messages.map((message) => message.payload.event)).toMatchObject([
    { name: "first", tool_call_id: "call-1", args: { query: "agent" } },
    { name: "second", message_id: "assistant-2" },
  ])
})

it("keeps reused call IDs separate and routes execution to the latest declaration", () => {
  const { result } = renderHook(() => useThread())
  const first = callEvent({ name: "lookup", args: { value: "one" } })
  const second = callEvent({ message_id: "assistant-2", name: "lookup", args: { value: "two" } })
  act(() => {
    for (const event of [
      first, first,
      toolEvent("agent.session.turn.tool.started", { tool_name: "lookup" }),
      toolEvent("agent.session.turn.tool.output.delta", { delta: "first" }),
      toolEvent("agent.session.turn.tool.error", { message: "failed" }),
      second, second, first,
      toolEvent("agent.session.turn.tool.started", { tool_name: "lookup" }),
      toolEvent("agent.session.turn.tool.output.delta", { delta: "second" }),
      toolEvent("agent.session.turn.tool.finished", { output: "done" }),
    ]) result.current.applyRunMessageEvent(event, "run-1")
  })
  const events = result.current.state.messages.map(message => message.payload.event as Record<string, unknown>)
  expect(events).toMatchObject([
    { message_id: "assistant-1", args: { value: "one" }, status: "error", error: "failed", output_deltas: ["first"] },
    { message_id: "assistant-2", args: { value: "two" }, status: "completed", output: "done", output_deltas: ["second"] },
  ])
  expect(events[0].activity_id).not.toBe(events[1].activity_id)
  expect(events[1]).not.toHaveProperty("error")
})

it("preserves a resumed execution when the next model reuses its ID", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "execute" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.finished", { output: "approved" }), "run-1")
    result.current.applyRunMessageEvent(callEvent({ name: "lookup" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.result", { output: "found" }), "run-1")
  })
  expect(result.current.state.messages.map(message => message.payload.event)).toMatchObject([
    { name: "execute", status: "completed", output: "approved" },
    { message_id: "assistant-1", name: "lookup", status: "completed", output: "found" },
  ])
})

it("hides only the ask_user declaration between two ordinary calls with the same ID", () => {
  const { result } = renderHook(() => useThread())
  const ask = callEvent({ message_id: "assistant-2", name: "ask_user" })
  act(() => {
    for (const event of [
      callEvent({ name: "lookup" }),
      toolEvent("agent.session.turn.tool.result", { output: "first" }),
      ask,
      toolEvent("agent.session.turn.tool.started", { tool_name: "ask_user" }),
      toolEvent("agent.session.turn.tool.error", { message: "GraphInterrupt" }),
      callEvent({ message_id: "assistant-3", name: "calculator" }),
      ask,
      toolEvent("agent.session.turn.tool.result", { output: "second" }),
    ]) result.current.applyRunMessageEvent(event, "run-1")
  })
  expect(result.current.state.messages.map(message => message.payload.event)).toMatchObject([
    { name: "lookup", output: "first" },
    { name: "calculator", output: "second" },
  ])
})

it("does not let an undeclared ask_user start hide another execution", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    for (const event of [
      toolEvent("agent.session.turn.tool.started", { tool_name: "lookup" }),
      toolEvent("agent.session.turn.tool.finished", { output: "first" }),
      toolEvent("agent.session.turn.tool.started", { tool_name: "ask_user" }),
      toolEvent("agent.session.turn.tool.error", { message: "GraphInterrupt" }),
      toolEvent("agent.session.turn.tool.started", { tool_name: "calculator" }),
      toolEvent("agent.session.turn.tool.finished", { output: "second" }),
    ]) result.current.applyRunMessageEvent(event, "run-1")
  })
  expect(result.current.state.messages.map(message => message.payload.event)).toMatchObject([
    { name: "lookup", output: "first" },
    { name: "calculator", output: "second" },
  ])
})

it("isolates concurrent namespaces and clears their activity routing for a full replay", () => {
  const { result } = renderHook(() => useThread())
  const left = callEvent({ name: "left", namespace: ["left"] })
  act(() => {
    result.current.applyRunMessageEvent(left, "run-1")
    result.current.applyRunMessageEvent(callEvent({ name: "right", namespace: ["right"] }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.result", { namespace: ["right"], output: "R" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.result", { namespace: ["left"], output: "L" }), "run-1")
  })
  expect(result.current.state.messages.map(message => message.payload.event)).toMatchObject([
    { name: "left", output: "L" },
    { name: "right", output: "R" },
  ])
  act(() => {
    result.current.clearRunStreamMessages("run-1")
    result.current.applyRunMessageEvent(left, "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", {
      namespace: ["left"], tool_name: "left",
    }), "run-1")
  })
  expect(result.current.state.messages.map(message => message.payload.event)).toMatchObject([
    { name: "left", message_id: "assistant-1", status: "running" },
  ])
})

it("closes a short-circuited tool from its result without a start", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(callEvent({ name: "search", args: {} }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.result", {
      output: { status: "error", content: "denied" },
    }), "run-1")
  })
  expect(result.current.state.messages.map(message => message.payload.event)).toMatchObject([
    { name: "search", tool_call_id: "call-1", status: "error" },
  ])
})

it("keeps a tool activity identity stable when execution arrives before its message", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", {
      tool_name: "search",
    }), "run-1")
  })
  const activityId = (result.current.state.messages[0].payload.event as Record<string, unknown>)
    .activity_id

  act(() => result.current.applyRunMessageEvent(callEvent({ tool_call_id: "call-1",
      name: "search", args: { query: "agent" }, index: 0 }), "run-1"))

  expect(result.current.state.messages).toHaveLength(1)
  expect(result.current.state.messages[0].payload.event).toMatchObject({
    activity_id: activityId,
    message_id: "assistant-1",
    status: "running",
  })
})

it("preserves identical consecutive text deltas", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(textEvent("m", "ha"), "run-1")
    result.current.applyRunMessageEvent(textEvent("m", "ha"), "run-1")
    result.current.flushStream("thread-1")
  })
  expect(result.current.state.messages[0].payload.event).toMatchObject({ content: "haha" })
})

it("preserves a string tool input and detects nested ToolMessage failures", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", {
      tool_name: "subagent", input: "{}",
    }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.finished", {
      output: { update: { messages: [{ status: "error", content: "failed" }] } },
    }), "run-1")
  })

  expect(result.current.state.messages[0].payload.event).toMatchObject({
    args: "{}",
    status: "error",
  })
})

it("flushes preceding text at a tool boundary and preserves stream order", () => {
  vi.useFakeTimers()
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(textEvent("before", "Before the tool"), "run-1")
    result.current.applyRunMessageEvent(callEvent({ message_id: "before", name: "calculator", args: { a: 1, b: 2 } }), "run-1")
    result.current.applyRunMessageEvent(textEvent("after", "After the tool"), "run-1")
  })
  expect(result.current.state.messages.map((message) => message.payload.event)).toMatchObject([
    { message_id: "before", content: "Before the tool" },
    { tool_call_id: "call-1", name: "calculator", status: "pending" },
    { message_id: "after", content: "" },
  ])
  act(() => result.current.flushStream("thread-1"))
  expect(result.current.state.messages[2].payload.event).toMatchObject({ content: "After the tool" })
})

it("also flushes text before an execution event when no tool_call message was emitted", () => {
  vi.useFakeTimers()
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(textEvent("before", "Checking now"), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "web_search" }), "run-1")
  })
  expect(result.current.state.messages.map((message) => message.payload.event)).toMatchObject([
    { content: "Checking now" }, { name: "web_search", status: "running" },
  ])
})

it.each([
  ["agent.session.turn.tool.error", { message: "Command failed" }, "Command failed"],
  ["agent.session.turn.tool.finished", { output: { status: "error", content: "Permission denied" } }, undefined],
])("handles %s as a failed tool", (event, fields, error) => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "execute" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent(event as AgentRunStreamEvent["type"], fields), "run-1")
  })
  expect(result.current.state.messages).toHaveLength(1)
  expect(result.current.state.messages[0].payload.event).toMatchObject({ name: "execute", status: "error" })
  if (error) expect(result.current.state.messages[0].payload.event).toHaveProperty("error", error)
})

it("keeps streamed reasoning separate from body text", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    for (const delta of ["Let me ", "check."]) {
      result.current.applyRunMessageEvent(streamEvent("agent.session.turn.reasoning.delta", { message_id: "assistant-1", delta }), "run-1")
    }
    result.current.applyRunMessageEvent(textEvent("assistant-1", "The answer is 3."), "run-1")
    result.current.flushStream("thread-1")
  })
  expect(result.current.state.messages.map((message) => message.payload.event)).toMatchObject([
    { type: "reasoning", content: "Let me check." }, { content: "The answer is 3." },
  ])
})

it("isolates identical tool ids by Run and thread and ignores events from an unrelated Run", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "root" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "child" }, "child-1"), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.finished", { output: "root result" }), "run-1")
    result.current.applyRunMessageEvent({ ...toolEvent("agent.session.turn.tool.started", { tool_name: "other" }), run_id: "run-2" }, "run-2")
    result.current.applyRunMessageEvent({ ...toolEvent("agent.session.turn.tool.error", { message: "wrong Run" }), run_id: "run-3" }, "run-1")
  })
  expect(result.current.state.messages.map((message) => message.payload.event)).toMatchObject([
    { name: "root", status: "completed", thread_id: "thread-1" },
    { name: "child", status: "running", thread_id: "child-1" },
    { name: "other", status: "running", run_id: "run-2" },
  ])
})

it.each([
  ["completed", "stopped"], ["failed", "stopped"],
  ["cancelled", "cancelled"], ["interrupted", "interrupted"],
])("flushes only the ending Run and settles unfinished tools on %s", (status, toolStatus) => {
  vi.useFakeTimers()
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "execute" }), "run-1")
    for (const runId of ["run-1", "run-2"]) {
      result.current.applyRunMessageEvent(textEvent(`assistant-${runId}`, runId, { run_id: runId }), runId)
    }
    result.current.applyRunMessageEvent(streamEvent(`agent.session.turn.${status}` as AgentRunStreamEvent["type"], { status }), "run-1")
  })
  expect(result.current.state.messages.map((message) => message.payload.event)).toMatchObject([
    { status: toolStatus }, { run_id: "run-1", content: "run-1" }, { run_id: "run-2", content: "" },
  ])
})

it("replaces streamed tools and reasoning with persisted history without duplicates", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "calculator" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.finished", { output: "3" }), "run-1")
    result.current.applyRunMessageEvent(streamEvent("agent.session.turn.reasoning.delta", { message_id: "assistant-1", delta: "Checked." }), "run-1")
    result.current.setThread({
      thread_id: "thread-1",
      title: "Session",
    } as ThreadDetailResponse["thread"])
    result.current.setMessages([
      { message_id: 9, role: "tool", content: "3", run: { run_id: "run-1" }, tool_calls: [
        { tool_call_id: "call-1", name: "calculator", args: {}, status: "completed", output: "3", error: null },
      ] },
      { message_id: 10, role: "assistant", content: "3", reasoning_content: "Checked.", run: { run_id: "run-1" } },
    ] as ThreadDetailResponse["messages"])
  })
  expect(result.current.state.messages.map((message) => message.payload.event)).toMatchObject([
    { type: "tool_call", status: "completed", output: "3" },
    { type: "reasoning", content: "Checked." },
    { message_id: 10, content: "3" },
  ])
})

it("restores multiple streamed activities of one Run in their original order after reload", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(
      toolEvent("agent.session.turn.tool.started", { tool_call_id: "call-1", tool_name: "calculator" }), "run-1")
    result.current.applyRunMessageEvent(
      toolEvent("agent.session.turn.tool.finished", { tool_call_id: "call-1", output: "3" }), "run-1")
    result.current.applyRunMessageEvent(
      toolEvent("agent.session.turn.tool.started", { tool_call_id: "call-2", tool_name: "search" }), "run-1")
    result.current.applyRunMessageEvent(
      toolEvent("agent.session.turn.tool.finished", { tool_call_id: "call-2", output: "found" }), "run-1")
    result.current.setMessages([
      { message_id: 8, role: "tool", content: "3", run: { run_id: "run-1" }, tool_calls: [
        { tool_call_id: "call-1", name: "calculator", args: {}, status: "completed", output: "3", error: null },
      ] },
      { message_id: 9, role: "tool", content: "found", run: { run_id: "run-1" }, tool_calls: [
        { tool_call_id: "call-2", name: "search", args: {}, status: "completed", output: "found", error: null },
      ] },
      { message_id: 10, role: "assistant", content: "done", run: { run_id: "run-1" } },
    ] as ThreadMessageResponse[])
  })
  const events = result.current.state.messages.map((message) => message.payload.event)
  expect(
    events.slice(0, 2).map((event) => (event as { name?: string }).name),
  ).toEqual(["calculator", "search"])
  expect(events[2]).toMatchObject({ message_id: 10, content: "done" })
})

it("updates Todo per thread and tolerates unrelated task events without adding empty cards", () => {
  const { result } = renderHook(() => useThread())
  const todo = (threadId: string, todos: unknown[]) => streamEvent("agent.session.state.updated", {
    thread_id: threadId, agent_state: { agent_todo: todos },
  })
  act(() => {
    result.current.applyRunMessageEvent(todo("thread-1", [{ content: "Search", status: "pending" }]), "run-1")
    result.current.applyRunMessageEvent(todo("child-1", [{ content: "Read", status: "in_progress" }]), "run-1")
    result.current.applyRunMessageEvent(todo("thread-1", []), "run-1")
    result.current.applyRunMessageEvent(streamEvent("agent.session.turn.task.updated"), "run-1")
  })
  expect(result.current.state.messages).toHaveLength(1)
  expect(result.current.state.messages[0].payload.event).toMatchObject({
    thread_id: "child-1", agent_state: { agent_todo: [{ content: "Read" }] },
  })
})

it("clears buffered text and interaction routing before reusing a call id", () => {
  vi.useFakeTimers()
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "ask_user" }), "run-1")
    result.current.applyRunMessageEvent(textEvent("assistant-1", "Previous thread"), "run-1")
    result.current.clearMessages()
    vi.advanceTimersByTime(1000)
  })
  expect(result.current.state.messages).toEqual([])
  act(() => result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.started", { tool_name: "calculator" }), "run-1"))
  expect(result.current.state.messages).toHaveLength(1)
  expect(result.current.state.messages[0].payload.event).toMatchObject({ name: "calculator", status: "running" })
})

const replayPage = [
  { message_id: 11, role: "assistant", content: "Previous answer", run: { run_id: "run-0" } },
  { message_id: 12, role: "user", content: "Question", run: { run_id: "run-1" } },
  { message_id: 13, role: "tool", message_type: "tool_audit", content: "found", run: { run_id: "run-1" },
    tool_calls: [{ tool_call_id: "call-1", name: "search", args: {}, status: "completed", output: "found", error: null }] },
] as ThreadMessageResponse[]

it.each(["before", "after"])("keeps one tool card when history arrives %s a full Run replay", (order) => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.setMessages([], 14)
    result.current.clearRunStreamMessages("run-1")
    if (order === "before") result.current.prependMessages(replayPage, 11)
    result.current.applyRunMessageEvent(callEvent({ name: "search" }), "run-1")
    result.current.applyRunMessageEvent(toolEvent("agent.session.turn.tool.result", { output: "found" }), "run-1")
    if (order === "after") result.current.prependMessages(replayPage, 11)
    result.current.applyRunMessageEvent(callEvent({ name: "calculator", message_id: "assistant-2" }), "run-1")
  })
  expect(result.current.state.nextBeforeMessageId).toBe(11)
  expect(result.current.state.messages.map(message => message.payload.event)).toMatchObject([
    { message_id: 11, content: "Previous answer" },
    { message_id: 12, content: "Question" },
    { message_id: "assistant-1", name: "search", output: "found" },
    { message_id: "assistant-2", name: "calculator" },
  ])
})

it("retains earlier history when a replay never delivers any events", () => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.clearRunStreamMessages("run-1")
    result.current.prependMessages(replayPage, null)
  })
  expect(result.current.state.messages.at(-1)?.payload.event).toMatchObject({ message_id: 13, name: "search" })
})

it.each(["setMessages", "clearMessages", "resetThread"] as const)("restores all history after %s ends a partial replay", (reset) => {
  const { result } = renderHook(() => useThread())
  act(() => {
    result.current.clearRunStreamMessages("run-1")
    result.current.applyRunMessageEvent(callEvent({ name: "search" }), "run-1")
    if (reset === "setMessages") result.current.setMessages([], 14)
    else result.current[reset]()
    result.current.prependMessages(replayPage, null)
  })
  expect(result.current.state.messages.at(-1)?.payload.event).toMatchObject({ message_id: 13, name: "search" })
})

it("loads earlier messages with ID deduplication without disturbing active streamed messages", async () => {
  const { result } = renderHook(() => useThread())
  const threadMeta = {
    thread_id: "thread-1",
    title: "Session",
    project_id: null,
    pinned: false,
    pinned_at: null,
    agent_id: "LeaderAgent",
    metadata: {},
    created_at: "2026-10-20T00:00:00Z",
    updated_at: "2026-10-20T00:00:00Z",
  }

  act(() => {
    result.current.setThread(threadMeta)
    result.current.setMessages(
      [
        { message_id: 20, role: "user", content: "Second question" },
        { message_id: 21, role: "assistant", content: "Second answer" },
      ] as ThreadMessageResponse[],
      20,
    )
    result.current.applyRunMessageEvent(textEvent("live-1", "Streaming reply"), "run-1")
    result.current.flushStream("thread-1")
  })

  expect(result.current.state.nextBeforeMessageId).toBe(20)

  let resolvePage!: (detail: ThreadDetailResponse) => void
  const detailSpy = vi.spyOn(threadApi, "getThreadDetail").mockReturnValueOnce(
    new Promise((resolve) => {
      resolvePage = resolve
    }),
  )

  const beforePrepend = vi.fn()
  let loadPromise!: Promise<boolean>
  act(() => {
    loadPromise = result.current.loadEarlierMessages({
      messageLimit: 50,
      onBeforePrepend: beforePrepend,
    })
  })
  expect(result.current.state.loadingEarlier).toBe(true)
  expect(detailSpy).toHaveBeenCalledWith(
    "thread-1",
    expect.any(AbortSignal),
    { before_message_id: 20, message_limit: 50 },
  )

  // Duplicate call while already loading is ignored.
  await act(async () => {
    expect(await result.current.loadEarlierMessages()).toBe(false)
  })
  expect(detailSpy).toHaveBeenCalledTimes(1)

  await act(async () => {
    resolvePage({
      thread: threadMeta,
      messages: [
        { message_id: 10, role: "user", content: "First question" },
        { message_id: 11, role: "assistant", content: "First answer" },
        { message_id: 20, role: "user", content: "Duplicate second question" },
      ] as ThreadMessageResponse[],
      next_before_message_id: null,
      active_run: null,
      pending_interaction: null,
    })
    expect(await loadPromise).toBe(true)
  })

  expect(beforePrepend).toHaveBeenCalledTimes(1)
  expect(result.current.state.loadingEarlier).toBe(false)
  expect(result.current.state.nextBeforeMessageId).toBeNull()
  expect(result.current.state.messages.map((message) => message.payload.event)).toMatchObject([
    { message_id: 10, content: "First question" },
    { message_id: 11, content: "First answer" },
    { message_id: 20, content: "Second question" },
    { message_id: 21, content: "Second answer" },
    { message_id: "live-1", content: "Streaming reply" },
  ])
})

it("aborts an in-flight earlier-history request when the thread is reset", async () => {
  const { result } = renderHook(() => useThread())
  const threadMeta = {
    thread_id: "thread-1",
    title: "Session",
    project_id: null,
    pinned: false,
    pinned_at: null,
    agent_id: "LeaderAgent",
    metadata: {},
    created_at: "2026-10-20T00:00:00Z",
    updated_at: "2026-10-20T00:00:00Z",
  }

  act(() => {
    result.current.setThread(threadMeta)
    result.current.setMessages(
      [{ message_id: 20, role: "user", content: "Latest" }] as ThreadMessageResponse[],
      20,
    )
  })

  let capturedSignal: AbortSignal | undefined
  let resolvePage!: (detail: ThreadDetailResponse) => void
  vi.spyOn(threadApi, "getThreadDetail").mockImplementationOnce((_id, signal) => {
    capturedSignal = signal
    return new Promise((resolve) => {
      resolvePage = resolve
    })
  })

  let loadPromise!: Promise<boolean>
  act(() => {
    loadPromise = result.current.loadEarlierMessages()
  })
  expect(capturedSignal?.aborted).toBe(false)

  act(() => {
    result.current.resetThread()
  })
  expect(capturedSignal?.aborted).toBe(true)

  await act(async () => {
    resolvePage({
      thread: threadMeta,
      messages: [{ message_id: 10, role: "user", content: "Stale" }] as ThreadMessageResponse[],
      next_before_message_id: null,
      active_run: null,
      pending_interaction: null,
    })
    expect(await loadPromise).toBe(false)
  })
  expect(result.current.state.messages).toEqual([])
})
