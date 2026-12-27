import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import type { TaskDetail } from "@/api/tasks"
import { SidebarProvider } from "@/components/ui/sidebar"
import { installBrowserStubs } from "@/test/browserStubs"
import { BackgroundJobsDrawer } from "./BackgroundJobsDrawer"

const task: TaskDetail = {
  task_id: "abc", kb_id: "docs", operation: "parse", status: "failed", stage: "failed",
  file_names: { one: "one.pdf" }, file_ids: ["one"], total: 1, completed: 1, failed: 1,
  results: [{ file_id: "one", success: false, error: "PDF corrupted" }], report: null,
  cancel_requested: false, attempts: 1, error: null, created_at: "2026-10-10T10:10:00Z",
  started_at: "2026-10-10T10:10:01Z", finished_at: "2026-10-10T10:10:04Z",
}
const running = { ...task, status: "running", stage: "parsing", failed: 0, completed: 0, results: [], finished_at: null }
const item = { ...task, kb_name: "Docs" }

function open(handle: (url: URL, init: RequestInit) => Response | Promise<Response>, total = 1) {
  vi.stubGlobal("fetch", (path: string, init: RequestInit) => {
    const url = new URL(path, "http://localhost")
    if (url.pathname === "/api/tasks/summary") return Response.json({ status_counts: { failed: total } })
    return handle(url, init)
  })
  render(<SidebarProvider><BackgroundJobsDrawer /></SidebarProvider>)
  fireEvent.click(screen.getByRole("button", { name: "Task center" }))
}

beforeEach(() => {
  installBrowserStubs()
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} unobserve() {} })
  localStorage.setItem("au.access_token", "offline")
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  localStorage.clear()
})

it("ignores stale results after searching and clears inaccessible tasks on refresh", async () => {
  let resolve!: (response: Response) => void
  let firstSignal: AbortSignal | null | undefined
  let denied = false
  open((url, init) => {
    if (denied) return Response.json({ detail: "Access revoked" }, { status: 403 })
    if (!url.searchParams.get("q")) {
      firstSignal = init.signal
      return new Promise<Response>(done => { resolve = done })
    }
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer offline")
    expect(url.searchParams.get("q")).toBe("A & B")
    expect(url.searchParams.get("offset")).toBe("0")
    return Response.json([])
  })
  fireEvent.change(await screen.findByRole("searchbox"), { target: { value: " A & B " } })
  expect(await screen.findByText("No matching tasks")).toBeTruthy()
  expect(firstSignal?.aborted).toBe(true)
  await act(async () => resolve(Response.json([item])))
  expect(screen.queryByText(/one.pdf/)).toBeNull()
  denied = true
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }))
  expect((await screen.findByRole("alert")).textContent).toBe("Access revoked")
  expect(screen.queryByText("No matching tasks")).toBeNull()
})

it("locks retry while pending, follows the returned ID and confirms cancellation once", async () => {
  let finish!: (response: Response) => void
  const posts: string[] = []
  let current = { ...running, task_id: "next" }
  open((url, init) => {
    if (init.method === "POST") {
      posts.push(url.pathname)
      if (url.pathname.endsWith("/retry")) return new Promise<Response>(done => { finish = done })
      current = { ...current, cancel_requested: true }
      return Response.json(current)
    }
    if (url.pathname === "/api/tasks") return Response.json([item])
    return Response.json(url.pathname === "/api/tasks/abc" ? task : current)
  })
  fireEvent.click(await screen.findByText(/one.pdf/))
  expect(await screen.findByText("PDF corrupted")).toBeTruthy()
  const retry = screen.getByRole("button", { name: "Retry failed parses" })
  fireEvent.click(retry)
  fireEvent.click(retry)
  expect(posts).toEqual(["/api/tasks/abc/retry"])
  await act(async () => finish(Response.json(current)))
  expect(await screen.findByText("next")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Cancel remaining" }))
  expect(posts).toHaveLength(1)
  fireEvent.click(screen.getByRole("button", { name: "Cancel task" }))
  await waitFor(() => expect(screen.getByRole("button", { name: "Cancelling" }).hasAttribute("disabled")).toBe(true))
  expect(posts).toEqual(["/api/tasks/abc/retry", "/api/tasks/next/cancel"])
})

it("recovers from detail errors and never offers parse retry for other operations", async () => {
  let first = true
  open(url => {
    if (url.pathname === "/api/tasks") return Response.json([item])
    if (first) {
      first = false
      return Response.json({ detail: "Service unavailable" }, { status: 503 })
    }
    return Response.json({ ...task, operation: "evaluation_run", report: { score: 0.7 } })
  })
  fireEvent.click(await screen.findByText(/one.pdf/))
  expect(await screen.findByText("Service unavailable")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }))
  expect(await screen.findByText(/"score": 0.7/)).toBeTruthy()
  expect(screen.queryByRole("button", { name: /Retry failed parses|Cancel remaining/ })).toBeNull()
})

it("shows conflicts and leaves the original task available", async () => {
  open((url, init) => {
    if (init.method === "POST") return Response.json({ detail: "File busy" }, { status: 409 })
    return Response.json(url.pathname === "/api/tasks" ? [item] : task)
  })
  fireEvent.click(await screen.findByText(/one.pdf/))
  fireEvent.click(await screen.findByRole("button", { name: "Retry failed parses" }))
  expect(await screen.findByText("File busy")).toBeTruthy()
  expect(screen.getByText("abc")).toBeTruthy()
})

it("paginates with the full count and resets the offset when a search changes", async () => {
  open(url => {
    const offset = url.searchParams.get("offset")
    const query = url.searchParams.get("q")
    return Response.json([{ ...item, kb_name: `${query || "all"}-offset-${offset}` }])
  }, 21)
  expect(await screen.findByText(/all-offset-0/)).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Next page" }))
  expect(await screen.findByText(/all-offset-20/)).toBeTruthy()
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "docs" } })
  expect(await screen.findByText(/docs-offset-0/)).toBeTruthy()
})

it("stops list polling when showing a terminal detail and aborts on close", async () => {
  let detailSignal: AbortSignal | null | undefined
  const calls: string[] = []
  open((url, init) => {
    calls.push(url.pathname)
    if (url.pathname === "/api/tasks") return Response.json([item])
    detailSignal = init.signal
    return Response.json(task)
  })
  fireEvent.click(await screen.findByText(/one.pdf/))
  expect(await screen.findByText("PDF corrupted")).toBeTruthy()
  fireEvent(document, new Event("visibilitychange"))
  expect(calls).toEqual(["/api/tasks", "/api/tasks/abc"])
  fireEvent.click(screen.getByRole("button", { name: "Close" }))
  expect(detailSignal?.aborted).toBe(true)
})
