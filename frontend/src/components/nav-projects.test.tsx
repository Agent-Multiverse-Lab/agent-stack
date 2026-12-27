import { afterEach, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react"
import { MemoryRouter, Route, Routes } from "react-router"

import { listThreads, renameThread } from "@/api/thread"
import { ProjectProvider } from "@/context/ProjectProvider"
import { listProjects } from "@/api/project"
import { NavProjects } from "@/components/nav-projects"
import { AppSidebar } from "@/components/app-sidebar"
import { SidebarProvider } from "@/components/ui/sidebar"
import { installBrowserStubs } from "@/test/browserStubs"
import type { ThreadMetadataResponse } from "@/api/thread"

vi.mock("@/api/thread", () => ({
  listThreads: vi.fn(),
  renameThread: vi.fn(),
  deleteThread: vi.fn(),
  updateThread: vi.fn(),
}))

vi.mock("@/api/project", () => ({
  createProject: vi.fn(),
  listProjects: vi.fn().mockResolvedValue([]),
}))

vi.mock("@/context/AuthContext", () => ({
  useAuth: () => ({ accessToken: "test-token", user: null, logout: vi.fn() }),
}))

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

const thread: ThreadMetadataResponse = {
  thread_id: "thread-1",
  title: "Old title",
  project_id: null,
  pinned: false,
  pinned_at: null,
  agent_id: "agent",
  metadata: {},
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

function mockThreads() {
  vi.mocked(listThreads).mockResolvedValue({
    items: [thread],
    has_more: false,
    next_cursor: null,
  })
  vi.mocked(renameThread).mockResolvedValue({ ...thread, title: "New title" })
}

it("collapses and expands the session history", async () => {
  installBrowserStubs()
  mockThreads()
  render(
    <MemoryRouter>
      <SidebarProvider><NavProjects onSearch={vi.fn()} /></SidebarProvider>
    </MemoryRouter>,
  )

  expect(await screen.findByRole("link", { name: "Old title" })).toBeTruthy()
  const toggle = screen.getByRole("button", { name: "Sessions" })
  expect(toggle.getAttribute("aria-expanded")).toBe("true")
  fireEvent.click(toggle)
  expect(toggle.getAttribute("aria-expanded")).toBe("false")
  expect(screen.queryByRole("link", { name: "Old title" })).toBeNull()
  fireEvent.click(toggle)
  expect(toggle.getAttribute("aria-expanded")).toBe("true")
  expect(screen.getByRole("link", { name: "Old title" })).toBeTruthy()
})

it("exposes pending actions without changing the accessible session name", async () => {
  installBrowserStubs()
  vi.mocked(listThreads).mockResolvedValue({
    items: [{
      ...thread,
      current_turn: {
        id: "turn", status: "requires_action", created_at: thread.created_at,
        started_at: null, completed_at: null, current_run_id: null, current_run: null,
        result_run_id: null, waitpoint: null, cancellation_pending: false,
      },
    }],
    has_more: false, next_cursor: null,
  })
  render(<MemoryRouter><SidebarProvider><NavProjects /></SidebarProvider></MemoryRouter>)
  expect(await screen.findByRole("link", { name: "Old title" })).toBeTruthy()
  expect(screen.getByRole("status", { name: "Waiting for your response" })).toBeTruthy()
})

it("peeks, pins and dismisses the session list without expanding the icon rail", async () => {
  installBrowserStubs()
  vi.mocked(listThreads).mockImplementation(async (options) => ({
    items: options?.pinned ? [] : [thread], has_more: false, next_cursor: null,
  }))
  vi.mocked(listProjects).mockResolvedValue([])
  render(<MemoryRouter><SidebarProvider open={false}>
    <ProjectProvider><AppSidebar onSearch={vi.fn()} onProfile={vi.fn()} onSettings={vi.fn()} /></ProjectProvider>
  </SidebarProvider></MemoryRouter>)
  const trigger = await screen.findByRole("button", { name: "Session history" })
  expect(trigger.getAttribute("aria-expanded")).toBe("false")
  fireEvent.keyDown(trigger, { key: "ArrowDown" })
  expect(await screen.findByRole("link", { name: "Old title" })).toBeTruthy()
  fireEvent.keyDown(window, { key: "Escape" })
  expect(document.activeElement).toBe(trigger)
  expect(screen.queryByRole("link", { name: "Old title" })).toBeNull()
  fireEvent.click(trigger)
  fireEvent.click(screen.getByRole("button", { name: "Pin session list" }))
  fireEvent.keyDown(window, { key: "Escape" })
  expect(screen.getByRole("link", { name: "Old title" })).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Unpin session list" }))
  expect(trigger.getAttribute("aria-expanded")).toBe("false")
  expect(document.activeElement).toBe(trigger)
  expect(listThreads).toHaveBeenCalledTimes(2)
})

it("refreshes the sidebar after an automatic title update", async () => {
  installBrowserStubs()
  mockThreads()
  render(
    <MemoryRouter>
      <SidebarProvider><NavProjects onSearch={vi.fn()} /></SidebarProvider>
    </MemoryRouter>,
  )
  expect(await screen.findByRole("link", { name: "Old title" })).toBeTruthy()
  vi.mocked(listThreads).mockResolvedValue({
    items: [{ ...thread, title: "Generated title" }], has_more: false, next_cursor: null,
  })
  act(() => window.dispatchEvent(new Event("thread-title-updated")))
  expect(await screen.findByRole("link", { name: "Generated title" })).toBeTruthy()
})

it("renames a session from the shadcn sidebar", async () => {
  installBrowserStubs()
  mockThreads()

  render(
    <MemoryRouter initialEntries={["/c/thread-1"]}>
      <SidebarProvider>
        <Routes>
          <Route
            path="/c/:threadId"
            element={<NavProjects onSearch={vi.fn()} />}
          />
        </Routes>
      </SidebarProvider>
    </MemoryRouter>,
  )

  expect(await screen.findByRole("link", { name: "Old title" })).toBeTruthy()
  fireEvent.click(
    screen.getByRole("button", {
      name: "Session actions: Old title",
    }),
  )
  fireEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
  fireEvent.change(screen.getByRole("textbox", { name: "Session title" }), {
    target: { value: "New title" },
  })
  fireEvent.click(screen.getByRole("button", { name: "Save" }))

  expect(await screen.findByRole("link", { name: "New title" })).toBeTruthy()
  expect(renameThread).toHaveBeenCalledWith("thread-1", "New title")
})

it("opens session search dialog from the sidebar header search button", async () => {
  installBrowserStubs()
  vi.mocked(listProjects).mockResolvedValue([])
  vi.mocked(listThreads).mockImplementation(async (options) => ({
    items: options?.pinned ? [] : [thread, { ...thread, thread_id: "thread-2", title: "Release plan" }],
    has_more: false,
    next_cursor: null,
  }))
  const onSearch = vi.fn()

  render(
    <MemoryRouter initialEntries={["/"]}>
      <SidebarProvider>
        <ProjectProvider><AppSidebar onSearch={onSearch} onProfile={vi.fn()} onSettings={vi.fn()} /></ProjectProvider>
      </SidebarProvider>
    </MemoryRouter>,
  )

  expect(await screen.findByRole("link", { name: "Old title" })).toBeTruthy()
  expect(screen.getByRole("link", { name: "Release plan" })).toBeTruthy()

  const searchButton = screen.getByRole("button", { name: "Search sessions" })
  const sidebarTrigger = screen.getAllByRole("button", { name: "Toggle Sidebar" })[0]
  expect(
    searchButton.compareDocumentPosition(sidebarTrigger) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy()

  fireEvent.click(searchButton)
  expect(onSearch).toHaveBeenCalledTimes(1)
})

it("paginates sessions using next_cursor when has_more is omitted", async () => {
  installBrowserStubs()
  const secondThread: ThreadMetadataResponse = {
    ...thread,
    thread_id: "thread-2",
    title: "Second page session",
  }
  vi.mocked(listThreads)
    .mockResolvedValueOnce({
      items: [thread],
      next_cursor: "cursor-page-2",
    })
    .mockResolvedValueOnce({
      items: [secondThread],
      next_cursor: null,
    })

  render(
    <MemoryRouter>
      <SidebarProvider><NavProjects onSearch={vi.fn()} /></SidebarProvider>
    </MemoryRouter>,
  )

  expect(await screen.findByRole("link", { name: "Old title" })).toBeTruthy()
  const loadMore = screen.getByRole("button", { name: "Load more" })
  fireEvent.click(loadMore)

  expect(await screen.findByRole("link", { name: "Second page session" })).toBeTruthy()
  expect(listThreads).toHaveBeenNthCalledWith(
    2,
    expect.objectContaining({ cursor: "cursor-page-2" }),
  )
  expect(screen.queryByRole("button", { name: "Load more" })).toBeNull()
})

it("does not reload sessions when switching between chats", async () => {
  installBrowserStubs()
  const secondThread: ThreadMetadataResponse = {
    ...thread,
    thread_id: "thread-2",
    title: "Second chat",
  }
  vi.mocked(listThreads).mockResolvedValue({
    items: [thread, secondThread],
    has_more: false,
    next_cursor: null,
  })

  render(
    <MemoryRouter initialEntries={["/c/thread-1"]}>
      <SidebarProvider>
        <Routes>
          <Route
            path="/c/:threadId"
            element={<NavProjects onSearch={vi.fn()} />}
          />
        </Routes>
      </SidebarProvider>
    </MemoryRouter>,
  )

  const firstLink = await screen.findByRole("link", { name: "Old title" })
  const secondLink = screen.getByRole("link", { name: "Second chat" })
  expect(firstLink.getAttribute("aria-current")).toBe("page")
  expect(listThreads).toHaveBeenCalledTimes(1)

  fireEvent.click(secondLink)

  expect(secondLink.getAttribute("aria-current")).toBe("page")
  expect(firstLink.getAttribute("aria-current")).toBeNull()
  expect(listThreads).toHaveBeenCalledTimes(1)
  expect(screen.queryByText("Loading…")).toBeNull()
})

it("does not flash loading text during background refreshes when sessions are displayed", async () => {
  installBrowserStubs()
  mockThreads()
  render(
    <MemoryRouter>
      <SidebarProvider><NavProjects onSearch={vi.fn()} /></SidebarProvider>
    </MemoryRouter>,
  )

  expect(await screen.findByRole("link", { name: "Old title" })).toBeTruthy()

  let resolveRefresh!: (value: {
    items: ThreadMetadataResponse[]
    has_more: boolean
    next_cursor: string | null
  }) => void
  vi.mocked(listThreads).mockReturnValueOnce(
    new Promise((resolve) => {
      resolveRefresh = resolve
    }),
  )

  act(() => window.dispatchEvent(new Event("thread-title-updated")))
  expect(screen.getByRole("link", { name: "Old title" })).toBeTruthy()
  expect(screen.queryByText("Loading…")).toBeNull()

  await act(async () => {
    resolveRefresh({
      items: [{ ...thread, title: "Updated title" }],
      has_more: false,
      next_cursor: null,
    })
  })
  expect(await screen.findByRole("link", { name: "Updated title" })).toBeTruthy()
})
