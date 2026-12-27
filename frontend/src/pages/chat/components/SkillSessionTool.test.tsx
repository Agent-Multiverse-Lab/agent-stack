import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { installBrowserStubs } from "@/test/browserStubs"
import { ToolCall } from "./ToolCall"

const request = vi.fn()
const id = "abc12345".repeat(4)
const path = "/api/skills/tools/receipts/" + id
const draft = {
  action: "install_skill", status: "pending", agent_slug: "researcher", slug: "inspect",
  source: "/workspace/output.zip", content: "# Inspect", files: ["notes.txt"],
}
const event = {
  name: "install_skill", status: "completed", args: { skill_names: ["inspect"], source: "/workspace/output.zip" },
  output: { status: "success", content: JSON.stringify({ id, status: "awaiting_user_confirmation" }) },
}

function reply(data: unknown, status = 200) {
  request.mockResolvedValueOnce(new Response(JSON.stringify(data), {
    status, headers: { "Content-Type": "application/json" },
  }))
}

beforeEach(() => {
  installBrowserStubs()
  localStorage.setItem("au.access_token", "test-only")
  vi.stubGlobal("fetch", request)
})

afterEach(() => {
  cleanup()
  localStorage.clear()
  vi.unstubAllGlobals()
  request.mockReset()
})

it("loads the owner review on demand and confirms only the private, agent-bound proposal", async () => {
  reply(draft)
  reply({ ...draft, status: "confirmed", content: null })
  render(<ToolCall event={event} />)
  expect(request).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole("button", { name: /Install skill inspect Review installation/ }))
  await screen.findByText("# Inspect")
  expect(screen.getByText("notes.txt")).toBeTruthy()
  expect(screen.getByText(/privately for researcher/)).toBeTruthy()
  expect(request.mock.calls[0][0]).toBe(path)
  expect(request).toHaveBeenCalledOnce()
  fireEvent.click(screen.getByRole("button", { name: "Confirm private installation" }))
  await screen.findByText("Installation confirmed")
  expect(request.mock.calls[1][0]).toBe(path + "/confirm")
  expect(request.mock.calls[1][1].method).toBe("POST")
  expect(request.mock.calls[1][1].body).toBeUndefined()
  expect(screen.queryByText("Confirm private installation")).toBeNull()
})

it("keeps a denied receipt private and never confirms an unrelated receipt", async () => {
  reply({ detail: "Not available" }, 404)
  reply({ action: "mark_for_improvement", status: "saved", reason: "Private note" })
  render(<ToolCall event={event} />)
  fireEvent.click(screen.getByRole("button"))
  await screen.findByText("Not available")
  fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  await screen.findByText("Tool receipt does not match this action.")
  expect(screen.queryByText("Private note")).toBeNull()
  expect(screen.queryByText("Confirm private installation")).toBeNull()
  expect(request).toHaveBeenCalledTimes(2)
})

it("replays an improvement receipt without displaying the reason in the summary", async () => {
  reply({ action: "mark_for_improvement", status: "saved", agent_slug: "leader", reason: "Check units" })
  render(<ToolCall block={{
    messageId: "m1", kind: "tool_call", toolCallId: "call", name: "mark_for_improvement",
    status: "completed", args: { reason: "Check units" }, output: { id, saved: true },
  }} />)
  expect(screen.queryByText("Check units")).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: /Record improvement Improvement saved/ }))
  await screen.findByText("Check units")
  expect(request).toHaveBeenCalledOnce()
  expect(screen.queryByText("Confirm private installation")).toBeNull()
})

it("keeps hook order stable when the streamed tool name changes", () => {
  const { rerender } = render(<ToolCall event={{ name: "", status: "pending" }} />)
  rerender(<ToolCall event={event} />)
  expect(screen.getByRole("button", { name: /Install skill/ })).toBeTruthy()
  rerender(<ToolCall event={{ name: "mark_for_improvement", status: "running" }} />)
  expect(screen.getByRole("button", { name: /Record improvement/ })).toBeTruthy()
  rerender(<ToolCall event={{ name: "calculator", status: "completed" }} />)
  expect(screen.getByRole("button", { name: "Calculate Completed" })).toBeTruthy()
  expect(request).not.toHaveBeenCalled()
})

it("reports legacy failures and empty installs accurately without starting an action", async () => {
  const { rerender } = render(<ToolCall event={{ ...event, output: "未发现需要安装的 Skill" }} />)
  expect(screen.getByText("No skills found")).toBeTruthy()
  rerender(<ToolCall event={{ ...event, output: "已安装 Skill: first\n安装失败 (inspect): conflict" }} />)
  expect(screen.getByText("Failed")).toBeTruthy()
  fireEvent.click(screen.getByRole("button"))
  expect(screen.getByText(/安装失败/)).toBeTruthy()
  rerender(<ToolCall event={{ ...event, output: { status: "error", content: JSON.stringify({ id }) } }} />)
  await waitFor(() => expect(screen.getByText("Failed")).toBeTruthy())
  expect(request).not.toHaveBeenCalled()
})
