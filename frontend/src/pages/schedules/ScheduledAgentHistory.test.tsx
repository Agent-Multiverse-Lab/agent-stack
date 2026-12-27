import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { afterEach, expect, it, vi } from "vitest"

import { listOccurrences, type ScheduleOccurrence } from "@/api/schedule"
import { ScheduledAgentHistory } from "@/pages/schedules/ScheduledAgentHistory"

vi.mock("@/api/schedule", () => ({ listOccurrences: vi.fn() }))
const list = vi.mocked(listOccurrences)

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
})

const timestamp = "2026-12-25T10:30:00Z"
function occurrence(id: string, patch: Partial<ScheduleOccurrence> = {}): ScheduleOccurrence {
  return {
    occurrence_id: id, scheduled_for: timestamp, created_at: timestamp, updated_at: timestamp,
    trigger: "scheduled", status: "submitted", error: null,
    request_id: id, request_status: "dispatched", turn_id: "turn", turn_status: "completed",
    run_id: "run", session_available: true, ...patch,
  }
}

function history(scheduleId = "s1", revision = 0) {
  return (
    <MemoryRouter>
      <ScheduledAgentHistory scheduleId={scheduleId} threadId="a/b" revision={revision} />
    </MemoryRouter>
  )
}

it("prioritizes turn then request state, linking only available sessions", async () => {
  list.mockResolvedValue([
    occurrence("1", { trigger: "manual" }),
    occurrence("2", { turn_status: null, request_status: "queued", session_available: false }),
    occurrence("3", {
      request_id: null, request_status: null, turn_status: null, status: "skipped",
      session_available: false, error: "Previous run is still active",
    }),
  ])
  render(history())
  const link = await screen.findByRole("link", { name: /Open session/ })
  expect(link.getAttribute("href")).toBe("/c/a%2Fb")
  expect(within(link).getByText("Manual run")).toBeTruthy()
  expect(within(link).getByText("Completed")).toBeTruthy()
  expect(screen.getByText("Queued")).toBeTruthy()
  expect(screen.getByText("Skipped")).toBeTruthy()
  expect(screen.getByText("Previous run is still active")).toBeTruthy()
  expect(screen.getAllByRole("link")).toHaveLength(1)
})

it("uses one extra row for pagination, retries the failed page, and refreshes from the start", async () => {
  list.mockResolvedValueOnce(Array.from({ length: 11 }, (_, i) => occurrence(String(i))))
    .mockRejectedValueOnce(new Error("Network unavailable"))
    .mockResolvedValueOnce([occurrence("10", { trigger: "manual" })])
    .mockResolvedValueOnce([])
  render(history())
  expect(await screen.findAllByRole("listitem")).toHaveLength(10)
  fireEvent.click(screen.getByRole("button", { name: "Next page" }))
  expect((await screen.findByRole("alert")).textContent).toBe("Network unavailable")
  fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  expect(await screen.findByText("Manual run")).toBeTruthy()
  expect(screen.getByRole("button", { name: "Next page" })).toHaveProperty("disabled", true)
  fireEvent.click(screen.getByRole("button", { name: "Refresh run history" }))
  expect(await screen.findByText("No runs yet")).toBeTruthy()
  expect(list.mock.calls.map(([, limit, offset]) => [limit, offset])).toEqual([[11, 0], [11, 10], [11, 10], [11, 0]])
})

it("ignores late responses after switching tasks and resets history on revision changes", async () => {
  let finish!: (rows: ScheduleOccurrence[]) => void
  list.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    .mockResolvedValueOnce([])
    .mockResolvedValueOnce([occurrence("2", { turn_status: "waiting" })])
  const { rerender } = render(history())
  rerender(history("s2"))
  expect(await screen.findByText("No runs yet")).toBeTruthy()
  expect(list.mock.calls[0][3]?.aborted).toBe(true)
  await act(async () => finish([occurrence("1")]))
  expect(screen.queryByText("Completed")).toBeNull()
  rerender(history("s2", 1))
  expect(await screen.findByText("Waiting")).toBeTruthy()
  expect(list.mock.calls.map(([id]) => id)).toEqual(["s1", "s2", "s2"])
})
