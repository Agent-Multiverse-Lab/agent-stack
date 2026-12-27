import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import type { Schedule } from "@/api/schedule"
import SchedulesPage from "@/pages/schedules/SchedulesPage"
import { installBrowserStubs } from "@/test/browserStubs"

const api = vi.hoisted(() => ({
  apiGet: vi.fn(), apiPost: vi.fn(), apiFetch: vi.fn(), apiDelete: vi.fn(),
}))
vi.mock("@/api/client", () => ({ apiClient: api }))
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }))

const daily: Schedule = {
  schedule_id: "a", name: "Daily review", agent_id: "research", thread_id: "abc", thread_title: "Notes",
  session_available: true, model_spec: null, enabled: true, query: "Review yesterday", interval_minutes: 1440,
  next_fire_at: "2099-02-01T09:00:00Z", last_fire_at: null, created_at: "", last_error: null, last_request_id: null,
}
const paused = { ...daily, schedule_id: "b", name: "Brief", enabled: false, session_available: false }
const listPath = "/api/scheduled-tasks?limit=100&offset=0"

function setup() {
  render(<MemoryRouter initialEntries={["/schedules"]}><SchedulesPage /></MemoryRouter>)
}

beforeEach(() => {
  installBrowserStubs()
  api.apiGet.mockImplementation(async (url: string) => url === listPath ? [daily, paused] : [])
})
afterEach(() => {
  cleanup()
  vi.resetAllMocks()
  vi.unstubAllGlobals()
})

it("retries a failed load and searches beyond the first API page", async () => {
  api.apiGet.mockRejectedValueOnce(new Error("Offline"))
    .mockResolvedValueOnce(Array.from({ length: 100 }, (_, i) => ({ ...daily, schedule_id: String(i) })))
    .mockResolvedValueOnce([paused])
  setup()
  expect((await screen.findByRole("alert")).textContent).toContain("Offline")
  fireEvent.click(screen.getByText("Retry"))
  await screen.findByText("Brief")
  expect(api.apiGet.mock.calls[2][0]).toBe("/api/scheduled-tasks?limit=100&offset=100")
  fireEvent.change(screen.getByLabelText("Search schedules"), { target: { value: "brief" } })
  expect(screen.queryByText("Daily review")).toBeNull()
  fireEvent.click(screen.getByText("Brief"))
  expect(await screen.findByText("Session unavailable")).toBeTruthy()
  expect(screen.getByRole("button", { name: "Resume" })).toHaveProperty("disabled", true)
  expect(screen.getByRole("button", { name: "Run now" })).toHaveProperty("disabled", true)
  expect(screen.queryByRole("link")).toBeNull()
})

it("pauses in place, keeps a manual retry idempotent and confirms deletion", async () => {
  api.apiFetch.mockImplementation(async () => {
    const updated = { ...daily, enabled: false }
    api.apiGet.mockImplementation(async (url: string) => url === listPath ? [updated, paused] : [])
    return { json: async () => updated }
  })
  api.apiPost.mockRejectedValueOnce(new TypeError("Lost response")).mockResolvedValue({ status: "submitted" })
  setup()
  fireEvent.click(await screen.findByText("Daily review"))
  expect(screen.getByRole("link", { name: "Notes" }).getAttribute("href")).toBe("/c/abc")
  fireEvent.click(screen.getByText("Pause"))
  await screen.findByText("Resume")
  expect(api.apiFetch).toHaveBeenCalledWith("/api/scheduled-tasks/a",
    expect.objectContaining({ method: "PATCH", body: '{"enabled":false}', requiresAuth: true }))
  const run = screen.getByRole("button", { name: "Run now" })
  fireEvent.click(run)
  await waitFor(() => expect(run).toHaveProperty("disabled", false))
  fireEvent.click(run)
  await waitFor(() => expect(api.apiPost).toHaveBeenCalledTimes(2))
  expect(api.apiPost.mock.calls[0]).toEqual(api.apiPost.mock.calls[1])
  expect(api.apiPost.mock.calls[0]).toEqual(["/api/scheduled-tasks/a/run-now", undefined, {
    headers: { "Idempotency-Key": expect.any(String) }, requiresAuth: true,
  }])
  await waitFor(() => expect(run).toHaveProperty("disabled", false))
  fireEvent.click(screen.getByRole("button", { name: "Delete schedule" }))
  const dialog = await screen.findByRole("dialog")
  expect(api.apiDelete).not.toHaveBeenCalled()
  fireEvent.click(within(dialog).getByText("Delete"))
  await waitFor(() => expect(screen.queryByText("Daily review")).toBeNull())
  expect(api.apiDelete).toHaveBeenCalledWith("/api/scheduled-tasks/a", { requiresAuth: true })
  fireEvent.click(screen.getByRole("button", { name: /Scheduled 0/ }))
  expect(screen.getByText("No matching schedules")).toBeTruthy()
})
