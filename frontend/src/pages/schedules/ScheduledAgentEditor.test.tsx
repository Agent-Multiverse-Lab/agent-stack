import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { createSchedule, updateSchedule, type Schedule } from "@/api/schedule"
import { createThread, listChatAgents, listThreads, type ThreadResponse } from "@/api/thread"
import { ScheduledAgentEditor } from "@/pages/schedules/ScheduledAgentEditor"
import { installBrowserStubs } from "@/test/browserStubs"

vi.mock("@/api/thread", () => ({ createThread: vi.fn(), listChatAgents: vi.fn(), listThreads: vi.fn() }))
vi.mock("@/api/schedule", () => ({ createSchedule: vi.fn(), updateSchedule: vi.fn() }))
vi.mock("@/context/projects", () => ({
  useProjects: () => ({ projects: [{ project_id: "p", name: "Research" }], refresh: vi.fn() }),
}))
vi.mock("@/context/ModelContext", () => ({
  useModel: () => ({
    models: [{ id: "test:offline", provider_name: "Test", name: "Offline", is_available: true }],
    selectedModelId: "test:offline",
  }),
}))

const thread: ThreadResponse = {
  uid: "me", thread_id: "thread", title: "Weekly reports", agent_id: "reports",
  metadata: {}, config_snapshot: { model_spec: "test:offline" }, project_id: null, pinned: false, pinned_at: null,
  created_at: "", updated_at: "",
}
const schedule: Schedule = {
  schedule_id: "a", name: "Weekly", thread_id: thread.thread_id, thread_title: thread.title,
  query: "Send report", model_spec: "test:offline", agent_id: thread.agent_id, interval_minutes: 10080,
  session_available: true, next_fire_at: "2099-01-01T01:30:22Z", enabled: true, created_at: "",
  last_request_id: null, last_error: null, last_fire_at: null,
}

const onSaved = vi.fn()
function setup(value: Schedule | null = null) {
  render(<ScheduledAgentEditor schedule={value} onClose={vi.fn()} onSaved={onSaved} />)
}

async function selectOption(field: string, name: string) {
  fireEvent.click(screen.getByRole("combobox", { name: field }))
  const option = await screen.findByRole("option", { name })
  fireEvent.pointerDown(option, { pointerType: "mouse" })
  fireEvent.click(option)
}

beforeEach(() => {
  installBrowserStubs()
  vi.mocked(listThreads).mockResolvedValue({ items: [thread], next_cursor: null })
  vi.mocked(createSchedule).mockResolvedValue(schedule)
  vi.mocked(updateSchedule).mockResolvedValue(schedule)
})

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
  vi.unstubAllGlobals()
})

it("pages through chats, validates the prompt and future time, and sends a local date as an instant", async () => {
  vi.mocked(listThreads).mockResolvedValueOnce({
    items: [{ ...thread, title: "Older notes", thread_id: "first" }], next_cursor: "second-page",
  })
  setup()
  fireEvent.click(await screen.findByText("Load more sessions"))
  fireEvent.click(await screen.findByText(thread.title))
  expect(listThreads).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: "second-page" }))
  const submit = screen.getByRole("button", { name: "Create schedule" })
  fireEvent.change(screen.getByLabelText("Task instructions"), { target: { value: "   " } })
  fireEvent.click(submit)
  expect(screen.getByRole("alert").textContent).toMatch(/Enter task instructions/)
  fireEvent.change(screen.getByLabelText("Task instructions"), { target: { value: " Send report " } })
  fireEvent.change(screen.getByLabelText("Next run"), { target: { value: "2000-08-09T18:00" } })
  fireEvent.click(submit)
  expect(screen.getByRole("alert").textContent).toMatch(/future time/)
  expect(createSchedule).not.toHaveBeenCalled()
  const local = "2099-08-09T18:00"
  fireEvent.change(screen.getByLabelText("Next run"), { target: { value: local } })
  fireEvent.click(submit)
  await waitFor(() => expect(onSaved).toHaveBeenCalledWith(schedule))
  expect(createSchedule).toHaveBeenCalledWith({
    name: null, thread_id: "thread", query: "Send report", start_at: new Date(local).toISOString(),
    model_spec: null, interval_minutes: null,
  }, expect.any(String))
  expect(createThread).not.toHaveBeenCalled()
})

it("keeps a created chat and the same request key when retrying a failed schedule", async () => {
  vi.mocked(listChatAgents).mockResolvedValue([
    { id: "reports", name: "Reporter", description: "", enabled: true, internal_only: false },
  ])
  vi.mocked(createThread).mockResolvedValue(thread)
  vi.mocked(createSchedule).mockRejectedValueOnce(new TypeError("Offline"))
  setup()
  fireEvent.click(screen.getByText("New chat"))
  await screen.findByText("Reporter")
  fireEvent.change(screen.getByLabelText("Task instructions"), { target: { value: "Send report" } })
  await selectOption("Project", "Research")
  const submit = screen.getByRole("button", { name: "Create schedule" })
  fireEvent.click(submit)
  expect((await screen.findByRole("alert")).textContent).toBe("Offline")
  expect(screen.getByText("Chat created. Retrying uses this chat.")).toBeTruthy()
  fireEvent.click(submit)
  await waitFor(() => expect(onSaved).toHaveBeenCalledWith(schedule))
  expect(createThread).toHaveBeenCalledTimes(1)
  expect(createThread).toHaveBeenCalledWith("reports", "test:offline", "p", expect.any(String))
  expect(vi.mocked(createSchedule).mock.calls[0]).toEqual(vi.mocked(createSchedule).mock.calls[1])
})

it("allows an explicit model when the chat has no saved model", async () => {
  vi.mocked(listThreads).mockResolvedValue({ items: [{ ...thread, config_snapshot: { model_spec: null } }], next_cursor: null })
  setup()
  fireEvent.click(await screen.findByText(thread.title))
  fireEvent.change(screen.getByLabelText("Task instructions"), { target: { value: "Send report" } })
  fireEvent.click(screen.getByText("Create schedule"))
  expect(screen.getByRole("alert").textContent).toBe("Select an enabled model")
  await selectOption("Model", "Test · Offline")
  fireEvent.click(screen.getByText("Create schedule"))
  await waitFor(() => expect(createSchedule).toHaveBeenCalledWith(
    expect.objectContaining({ model_spec: "test:offline" }), expect.any(String),
  ))
})

it("clears overrides without changing the chat, precision of the next run or enabled state", async () => {
  setup(schedule)
  expect(screen.queryByText("New chat")).toBeNull()
  await selectOption("Model", "Use chat model")
  await selectOption("Repeat", "Once")
  fireEvent.click(screen.getByText("Save changes"))
  await waitFor(() => expect(onSaved).toHaveBeenCalled())
  expect(updateSchedule).toHaveBeenCalledWith("a", { model_spec: null, interval_minutes: null })
  expect(listThreads).not.toHaveBeenCalled()
})

it.each([null, "2001-01-01T00:00:00Z"])("restarts a completed or expired one-shot (%s) with custom minutes", async (due) => {
  setup({ ...schedule, next_fire_at: due, enabled: false, interval_minutes: null })
  const local = "2099-12-29T21:00"
  fireEvent.change(screen.getByLabelText("Next run"), { target: { value: local } })
  await selectOption("Repeat", "Custom interval")
  fireEvent.change(screen.getByLabelText("Interval in minutes"), { target: { value: "17" } })
  fireEvent.click(screen.getByText("Save and enable"))
  await waitFor(() => expect(updateSchedule).toHaveBeenCalledWith("a", {
    enabled: true, start_at: new Date(local).toISOString(), interval_minutes: 17,
  }))
})
