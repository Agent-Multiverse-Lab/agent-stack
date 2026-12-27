import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { apiClient } from "@/api/client"
import { installBrowserStubs } from "@/test/browserStubs"
import { ChatWorkspaceSidebar } from "./ChatWorkspaceSidebar"

beforeEach(installBrowserStubs)
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

it("resizes the split preview by keyboard and restores the divider on double-click", () => {
  render(
    <ChatWorkspaceSidebar
      open tab="files" onTabChange={vi.fn()} onClose={vi.fn()}
      runId={null} runStatus={null} statusLabel="" statusDotClass="" active={false} messages={[]}
    />,
  )
  const handle = screen.getByRole("separator", { name: "Resize preview" })
  expect(handle.getAttribute("aria-valuenow")).toBe("50")
  fireEvent.keyDown(handle, { key: "ArrowLeft" })
  expect(handle.getAttribute("aria-valuenow")).toBe("55")
  fireEvent.keyDown(handle, { key: "End" })
  fireEvent.keyDown(handle, { key: "ArrowLeft" })
  expect(handle.getAttribute("aria-valuenow")).toBe("75")
  fireEvent.doubleClick(handle)
  expect(handle.getAttribute("aria-valuenow")).toBe("50")
  fireEvent.click(screen.getByRole("button", { name: "Expand preview" }))
  expect(screen.queryByRole("separator", { name: "Resize preview" })).toBeNull()
})

async function searchWorkspace() {
  render(
    <ChatWorkspaceSidebar
      open tab="files" threadId="chat" onTabChange={vi.fn()} onClose={vi.fn()}
      runId={null} runStatus={null} statusLabel="" statusDotClass="" active={false} messages={[]}
    />,
  )
  await screen.findByText("This folder is empty")
  fireEvent.click(screen.getByRole("button", { name: "Search workspace files" }))
  return screen.getByRole("textbox", { name: "Search workspace files" })
}

it("shows the full path and opens a nested directory using its virtual path", async () => {
  const get = vi.spyOn(apiClient, "apiGet").mockResolvedValue({ entries: [] })
    .mockResolvedValueOnce({ entries: [] })
    .mockResolvedValueOnce([{ name: "data", path: "/workspace/docs/data/", is_dir: true }])
  const input = await searchWorkspace()
  fireEvent.change(input, { target: { value: "data" } })
  const result = await screen.findByText("/workspace/docs/data")
  expect(get).toHaveBeenCalledWith("/api/mention/search?query=data&thread_id=chat",
    expect.objectContaining({ requiresAuth: true, signal: expect.any(AbortSignal) }))
  fireEvent.click(result)
  await waitFor(() => expect(get).toHaveBeenLastCalledWith(
    "/api/sandbox/workspace?thread_id=chat&path=%2Fworkspace%2Fdocs%2Fdata", { requiresAuth: true },
  ))
  expect((input as HTMLInputElement).value).toBe("")
})

it("cancels the in-flight lookup on Escape and restores the current directory", async () => {
  const get = vi.spyOn(apiClient, "apiGet").mockResolvedValue({ entries: [] })
    .mockResolvedValueOnce({ entries: [] })
    .mockImplementationOnce(() => new Promise(() => {}))
  const input = await searchWorkspace()
  fireEvent.change(input, { target: { value: "missing" } })
  await waitFor(() => expect(get).toHaveBeenCalledTimes(2))
  const signal = get.mock.calls[1][1].signal
  expect(signal?.aborted).toBe(false)
  fireEvent.keyDown(input, { key: "Escape" })
  expect(signal?.aborted).toBe(true)
  expect(await screen.findByText("This folder is empty")).toBeTruthy()
})

it("clears a revoked image Blob URL when closing the sidebar so reopening never flashes it", async () => {
  vi.spyOn(apiClient, "apiGet").mockResolvedValue({
    entries: [{ name: "chart.png", path: "/workspace/chart.png", kind: "file", size: 12 }],
  })
  let resolveSecondDownload!: (response: Response) => void
  vi.spyOn(apiClient, "apiFetch")
    .mockResolvedValueOnce(new Response(new Blob(["img-1"], { type: "image/png" })))
    .mockImplementationOnce(() => new Promise((resolve) => {
      resolveSecondDownload = resolve
    }))

  let objectUrlSeq = 0
  const createUrl = vi.spyOn(URL, "createObjectURL").mockImplementation(() => `blob:img-${++objectUrlSeq}`)
  const revokeUrl = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {})

  const props = {
    tab: "files" as const,
    threadId: "chat",
    onTabChange: vi.fn(),
    onClose: vi.fn(),
    runId: null,
    runStatus: null,
    statusLabel: "",
    statusDotClass: "",
    active: false,
    messages: [],
  }

  const { rerender } = render(<ChatWorkspaceSidebar open {...props} />)
  fireEvent.click(await screen.findByText("chart.png"))

  const firstImage = await screen.findByRole("img", { name: "chart.png" })
  expect(firstImage.getAttribute("src")).toBe("blob:img-1")

  rerender(<ChatWorkspaceSidebar open={false} {...props} />)
  expect(revokeUrl).toHaveBeenCalledWith("blob:img-1")

  rerender(<ChatWorkspaceSidebar open {...props} />)
  expect(screen.queryByRole("img", { name: "chart.png" })).toBeNull()
  expect(screen.getByText("Loading file content…")).toBeTruthy()

  resolveSecondDownload(new Response(new Blob(["img-2"], { type: "image/png" })))
  const secondImage = await screen.findByRole("img", { name: "chart.png" })
  expect(secondImage.getAttribute("src")).toBe("blob:img-2")
  expect(createUrl).toHaveBeenCalledTimes(2)
})

it("labels the task progressbar and displays Run ID in agent state", () => {
  render(
    <ChatWorkspaceSidebar
      open
      tab="state"
      threadId="chat"
      onTabChange={vi.fn()}
      onClose={vi.fn()}
      runId="run-42"
      contextUsage={<span>12K / 128K</span>}
      runStatus="running"
      statusLabel="In progress"
      statusDotClass="bg-primary"
      active
      messages={[
        {
          type: "ai",
          payload: {
            type: "tool",
            event: {
              name: "agent_state",
              agent_state: {
                agent_todo: [
                  { content: "Collect files", status: "completed" },
                  { content: "Summarize", status: "in_progress" },
                ],
              },
            },
          },
        },
      ]}
    />,
  )

  expect(screen.getByText("12K / 128K")).toBeTruthy()
  expect(screen.getByText("Run ID")).toBeTruthy()
  expect(screen.getByText("run-42")).toBeTruthy()
  const progressbar = screen.getByRole("progressbar", { name: "Task progress" })
  expect(progressbar.getAttribute("aria-valuenow")).toBe("50")
  const tasks = screen.getByRole("button", { name: /Execution process/ })
  fireEvent.click(tasks)
  expect(tasks.getAttribute("aria-expanded")).toBe("false")
  expect(screen.queryByRole("progressbar")).toBeNull()
  fireEvent.click(tasks)
  expect(screen.getByText("Summarize")).toBeTruthy()
})
