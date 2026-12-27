import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { apiClient } from "@/api/client"
import { installBrowserStubs } from "@/test/browserStubs"
import { AgentSessionMessages } from "../AgentSessionMessages"
import type { ChatMessage } from "@/pages/chat/types"
import { extractArtifactsFromMessages } from "@/pages/chat/artifacts"
import { toChatMessages } from "@/pages/chat/hooks/useThread"

const name = "image-1234567890abcdef1234567890abcdef.png"
const path = "/workspace/outputs/" + name
const image = { operation: "generate", path, width: 1024, height: 1536 }
const fileResponse = () => new Response("mock PNG", { headers: { "Content-Type": "application/octet-stream" } })
const props = { threadId: "thread", currentRunId: "run", active: true, status: "running", waiting: false }
const event = {
  type: "tool_call", name: "generate_image", args: { prompt: "山水" }, tool_call_id: "call",
  status: "completed", output: { status: "success", content: JSON.stringify(image) }, thread_id: "thread", run_id: "run",
}

function tool(patch: Record<string, unknown> = {}): ChatMessage {
  return { type: "ai", payload: { type: "tool", event: { ...event, ...patch } } }
}

beforeEach(() => {
  installBrowserStubs()
  vi.spyOn(apiClient, "apiGet").mockResolvedValue({ entries: [] })
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it("links an authenticated preview, zoom and download to the actual output, not the arguments", async () => {
  const fetch = vi.spyOn(apiClient, "apiFetch").mockResolvedValue(fileResponse())
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {})
  const view = render(<AgentSessionMessages {...props} messages={[tool()]} />)
  expect(screen.getByRole("region", { name: "Artifacts" }).textContent).toContain(name)
  expect(fetch).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole("button", { name: "Generate image Completed" }))
  const card = within(await screen.findByRole("figure"))
  expect(card.getByText("1024 × 1536")).toBeTruthy()
  expect((await card.findByAltText("山水")).getAttribute("src")).toBe("blob:sandbox-preview")
  expect(fetch).toHaveBeenCalledWith(
    "/api/sandbox/workspace/download?thread_id=thread&path=" + encodeURIComponent(path),
    expect.objectContaining({ requiresAuth: true, cache: "no-store" }),
  )
  fireEvent.click(card.getByRole("button", { name: "Download " + name }))
  expect(click).toHaveBeenCalledOnce()
  fireEvent.click(card.getByRole("button", { name: "Preview " + name }))
  expect(within(await screen.findByRole("dialog")).getByAltText("山水")).toBeTruthy()
  expect(fetch).toHaveBeenCalledOnce()
  view.unmount()
  expect(URL.revokeObjectURL).toHaveBeenCalledTimes(2)
})

it("recovers edits from persisted tool JSON and retries only the file read", async () => {
  const fetch = vi.spyOn(apiClient, "apiFetch")
    .mockRejectedValueOnce(new Error("private"))
    .mockResolvedValueOnce(fileResponse())
  const output = JSON.stringify({ ...image, operation: "edit" })
  const messages = toChatMessages({
    role: "ai", message_id: 2, content: "", image_content: null, message_type: "tool_audit",
    status: "completed", request_id: null, run: null, created_at: "", updated_at: "", attachments: [],
    tool_calls: [{ ...event, name: "edit_image", output, error: null, status: "completed" }],
  })
  render(<AgentSessionMessages {...props} messages={messages} />)
  fireEvent.click(screen.getByRole("button", { name: "Edit image Completed" }))
  expect((await screen.findByRole("alert")).textContent).toContain("Preview failed")
  expect(screen.queryByText("private")).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  expect(await screen.findByAltText("山水")).toBeTruthy()
  expect(fetch).toHaveBeenCalledTimes(2)
})

it.each([
  { thread_id: "other" },
  { status: "error" },
  { status: "cancelled" },
  { status: "running" },
  { output: { status: "error", content: JSON.stringify(image) } },
  { error: "failed" },
  { output: { ...image, path: "/workspace/outputs/../private.png" } },
  { output: { ...image, path: "https://example.com/image.png" } },
  { output: { ...image, width: -1 } },
  { output: "https://example.com/image.png", name: "text_to_img_qwen_image" },
  { output: null, args: { ...image, filepaths: [path] } },
])("never creates a preview from unsafe or incomplete output %j", (patch) => {
  const fetch = vi.spyOn(apiClient, "apiFetch")
  const messages = [tool(patch)]
  expect(extractArtifactsFromMessages(messages, "thread")).toEqual([])
  render(<AgentSessionMessages {...props} messages={messages} />)
  fireEvent.click(screen.getByRole("button", { name: /Generate image/ }))
  expect(screen.queryByRole("figure")).toBeNull()
  expect(document.querySelector("img")).toBeNull()
  expect(fetch).not.toHaveBeenCalled()
})

it("rejects a text reply even on a successful HTTP status", async () => {
  vi.spyOn(apiClient, "apiFetch").mockResolvedValue(new Response("not an image"))
  render(<AgentSessionMessages {...props} messages={[tool()]} />)
  fireEvent.click(screen.getByRole("button", { name: "Generate image Completed" }))
  expect((await screen.findByRole("alert")).textContent).toContain("Preview failed")
  expect(URL.createObjectURL).not.toHaveBeenCalled()
})

it("discards a late response after the preview is closed", async () => {
  let resolve!: (value: Response) => void
  const pending = new Promise<Response>((done) => { resolve = done })
  const fetch = vi.spyOn(apiClient, "apiFetch").mockReturnValue(pending)
  render(<AgentSessionMessages {...props} messages={[tool()]} />)
  const open = screen.getByRole("button", { name: "Generate image Completed" })
  fireEvent.click(open)
  expect(screen.getByText("Loading preview…")).toBeTruthy()
  fireEvent.click(open)
  resolve(fileResponse())
  await waitFor(() => expect(fetch.mock.calls[0][1]?.signal?.aborted).toBe(true))
  expect(URL.createObjectURL).not.toHaveBeenCalled()
})
