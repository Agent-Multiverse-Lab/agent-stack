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
