import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter, Route, Routes } from "react-router"

import { createProject, deleteProject, listProjects, updateProject, type ProjectResponse } from "@/api/project"
import { listThreads, updateThread, type ThreadMetadataResponse } from "@/api/thread"
import { AppSidebar } from "@/components/app-sidebar"
import { SidebarProvider } from "@/components/ui/sidebar"
import { installBrowserStubs } from "@/test/browserStubs"

vi.mock("@/api/sandbox", () => ({
  WORKSPACE_ROOT: "/workspace",
  listSandboxWorkspace: async (_thread: string, path: string) => ({
    entries: path === "/workspace" ? [{ kind: "directory", name: "Demo", path: "/workspace/Demo" }] : [],
  }),
}))
vi.mock("@/api/project", () => ({ createProject: vi.fn(), deleteProject: vi.fn(), listProjects: vi.fn(), updateProject: vi.fn() }))
vi.mock("@/api/thread", () => ({ listThreads: vi.fn(), updateThread: vi.fn(), renameThread: vi.fn(), deleteThread: vi.fn() }))
vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ accessToken: "test-token", user: null, logout: vi.fn() }) }))

let projects: ProjectResponse[]
let threads: ThreadMetadataResponse[]
const now = "2026-11-13T00:00:00Z"

beforeEach(() => {
  installBrowserStubs()
  projects = [{ project_id: "proj-1", name: "Research", pinned: false, pinned_at: null, created_at: now, updated_at: now }]
  threads = [{ thread_id: "thread-1", title: "Analysis", agent_id: "leader", metadata: {}, project_id: null, pinned: false, pinned_at: null, created_at: now, updated_at: now }]
  vi.mocked(listProjects).mockImplementation(async () => [...projects])
  vi.mocked(listThreads).mockImplementation(async (options) => ({
    items: threads.filter((thread) => (!options?.pinned || thread.pinned) && (!options?.unassigned || thread.project_id === null) && (options?.project_id === undefined || thread.project_id === options.project_id)),
    has_more: false, next_cursor: null,
  }))
  vi.mocked(updateThread).mockImplementation(async (id, fields) => {
    threads = threads.map((thread) => thread.thread_id === id ? { ...thread, ...fields, pinned_at: fields.pinned === undefined ? thread.pinned_at : fields.pinned ? now : null } : thread)
    return threads.find((thread) => thread.thread_id === id)!
  })
  vi.mocked(createProject).mockImplementation(async (name) => {
    const project: ProjectResponse = { project_id: "proj-2", name, pinned: false, pinned_at: null, created_at: now, updated_at: now }
    projects = [...projects, project]
    return project
  })
  vi.mocked(updateProject).mockImplementation(async (projectId, fields) => {
    projects = projects.map((project) => project.project_id === projectId ? { ...project, ...fields, pinned_at: fields.pinned ? now : null } : project)
    return projects.find((project) => project.project_id === projectId)!
  })
  vi.mocked(deleteProject).mockImplementation(async (projectId) => {
    projects = projects.filter((project) => project.project_id !== projectId)
    threads = threads.map((thread) => thread.project_id === projectId ? { ...thread, project_id: null } : thread)
  })
})

afterEach(() => { cleanup(); vi.resetAllMocks(); vi.unstubAllGlobals() })

function mount() {
  return render(<MemoryRouter><SidebarProvider><AppSidebar onSearch={vi.fn()} onProfile={vi.fn()} onSettings={vi.fn()} /></SidebarProvider></MemoryRouter>)
}

async function menu(name: string) {
  fireEvent.click(await screen.findByRole("button", { name }))
}

it("selects an existing folder and links directly to a chat in the new project", async () => {
  mount()
  await menu("Project actions")
  fireEvent.click(await screen.findByRole("menuitem", { name: "New project" }))
  fireEvent.change(screen.getByRole("textbox", { name: "Project name" }), { target: { value: "Linked" } })
  fireEvent.click(await screen.findByRole("button", { name: "Demo" }))
  fireEvent.click(screen.getByRole("button", { name: "Save" }))
  const link = await screen.findByRole("link", { name: "New chat in Linked" })
  expect(link.getAttribute("href")).toBe("/?project=proj-2")
  expect(createProject).toHaveBeenCalledWith("Linked", "Demo", expect.any(String))
})

it("creates and renames projects, then deletes a project without deleting its sessions", async () => {
  threads[0].project_id = "proj-1"
  mount()
  await menu("Project actions")
  fireEvent.click(await screen.findByRole("menuitem", { name: "New project" }))
  fireEvent.change(screen.getByRole("textbox", { name: "Project name" }), { target: { value: "Release" } })
  fireEvent.click(screen.getByRole("button", { name: "Save" }))
  expect(await screen.findByRole("button", { name: "Release", expanded: true })).toBeTruthy()
  await menu("Project actions: Release")
  fireEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
  fireEvent.change(screen.getByRole("textbox", { name: "Project name" }), { target: { value: "Delivery" } })
  fireEvent.click(screen.getByRole("button", { name: "Save" }))
  expect(await screen.findByRole("button", { name: "Delivery", expanded: true })).toBeTruthy()
  await menu("Project actions: Research")
  fireEvent.click(await screen.findByRole("menuitem", { name: "Delete project" }))
  expect(deleteProject).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole("button", { name: "Delete" }))
  expect(await screen.findByRole("link", { name: "Analysis" })).toBeTruthy()
  await waitFor(() => expect(screen.queryByRole("button", { name: "Research" })).toBeNull())
})

it("hides the project list when empty and collapses or expands projects like sessions", async () => {
  projects = []
  mount()
  expect(await screen.findByRole("link", { name: "Analysis" })).toBeTruthy()
  const group = screen.getByRole("button", { name: "Projects" }).closest('[aria-label="Projects"]') as HTMLElement
  expect(within(group).queryByRole("list")).toBeNull()
  expect(screen.queryByText("No projects")).toBeNull()

  await menu("Project actions")
  fireEvent.click(await screen.findByRole("menuitem", { name: "New project" }))
  fireEvent.change(screen.getByRole("textbox", { name: "Project name" }), { target: { value: "Roadmap" } })
  fireEvent.click(screen.getByRole("button", { name: "Save" }))
  expect(await screen.findByRole("button", { name: "Roadmap", expanded: true })).toBeTruthy()

  const toggle = screen.getByRole("button", { name: "Projects" })
  const actionsButton = screen.getByRole("button", { name: "Project actions" })
  expect(toggle.parentElement).toBe(actionsButton.parentElement)
  expect(actionsButton.className).toContain("opacity-0")
  expect(actionsButton.className).toContain("group-hover/menu-item:opacity-100")

  expect(toggle.getAttribute("aria-expanded")).toBe("true")
  fireEvent.click(toggle)
  expect(toggle.getAttribute("aria-expanded")).toBe("false")
  expect(screen.queryByRole("button", { name: "Roadmap" })).toBeNull()
  fireEvent.click(toggle)
  expect(toggle.getAttribute("aria-expanded")).toBe("true")
  expect(screen.getByRole("button", { name: "Roadmap" })).toBeTruthy()
})

it("synchronizes project and session pins and keeps them after remount", async () => {
  const view = mount()
  expect(await screen.findByRole("link", { name: "Analysis" })).toBeTruthy()
  await menu("Session actions: Analysis")
  fireEvent.click(await screen.findByRole("menuitem", { name: "Pin" }))
  expect(await screen.findByRole("button", { name: "Unpin Analysis" })).toBeTruthy()
  await menu("Project actions: Research")
  fireEvent.click(await screen.findByRole("menuitem", { name: "Pin" }))
  expect(await screen.findByRole("button", { name: "Unpin Research" })).toBeTruthy()
  view.unmount()
  mount()
  expect(await screen.findByRole("button", { name: "Unpin Analysis" })).toBeTruthy()
  expect(await screen.findByRole("button", { name: "Unpin Research" })).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Unpin Analysis" }))
  await waitFor(() => expect(screen.queryByRole("button", { name: "Unpin Analysis" })).toBeNull())
  expect(screen.getByRole("link", { name: "Analysis" })).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Unpin Research" }))
  await waitFor(() => expect(screen.queryByRole("button", { name: "Pinned" })).toBeNull())
})

function history() {
  return within(screen.getByLabelText("Session history"))
}

function projectSessions() {
  return within(screen.getByLabelText("Project sessions"))
}

it("creates a project from a session without moving its directory or removing it from history", async () => {
  projects = []
  mount()
  expect(await screen.findByRole("link", { name: "Analysis" })).toBeTruthy()
  await menu("Session actions: Analysis")
  const addTrigger = await screen.findByRole("menuitem", { name: "Add to project" })
  expect(addTrigger.getAttribute("aria-disabled")).not.toBe("true")
  fireEvent.click(addTrigger)
  fireEvent.click(await screen.findByRole("menuitem", { name: "New project" }))
  fireEvent.change(screen.getByRole("textbox", { name: "Project name" }), { target: { value: "Research" } })
  fireEvent.click(screen.getByRole("button", { name: "Save" }))
  expect(await screen.findByRole("button", { name: "Research", expanded: true })).toBeTruthy()
  expect(createProject).toHaveBeenCalledWith("Research", "", expect.any(String))
  expect(await projectSessions().findByRole("link", { name: "Analysis" })).toBeTruthy()
  expect(history().getByRole("link", { name: "Analysis" })).toBeTruthy()
  expect(listThreads).toHaveBeenCalledWith(expect.objectContaining({ project_id: "proj-2", unassigned: false }))
  fireEvent.click(projectSessions().getByRole("button", { name: "Session actions: Analysis" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Remove from project" }))
  await waitFor(() => {
    expect(projectSessions().queryByRole("link", { name: "Analysis" })).toBeNull()
    expect(history().getByRole("link", { name: "Analysis" })).toBeTruthy()
  })
  await menu("Session actions: Analysis")
  fireEvent.click(await screen.findByRole("menuitem", { name: "Add to project" }))
  expect(await screen.findByRole("menuitem", { name: "New project" })).toBeTruthy()
  fireEvent.click(await screen.findByRole("menuitem", { name: "Research" }))
  await waitFor(() => {
    const projectThreads = document.getElementById("project-threads-proj-2") as HTMLElement
    expect(within(projectThreads).getByRole("link", { name: "Analysis" })).toBeTruthy()
  })
})

it.each([null, "agents/tasks/independent"])("links the active chat with folder %s across projects, keeping the same URL and history", async (folder) => {
  projects[0].workdir_path = "projects/one"
  projects.push({ ...projects[0], name: "Design", project_id: "proj-2", workdir_path: "projects/two" })
  threads[0].workdir_path = folder
  const view = render(
    <MemoryRouter initialEntries={["/c/thread-1"]}>
      <SidebarProvider><AppSidebar onSearch={vi.fn()} onProfile={vi.fn()} onSettings={vi.fn()} /></SidebarProvider>
    </MemoryRouter>,
  )
  await screen.findByRole("button", { name: "Research" })
  await menu("Projects")
  await menu("Session actions: Analysis")
  fireEvent.click(await screen.findByRole("menuitem", { name: "Add to project" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Research" }))
  expect(await screen.findByRole("button", { name: "Research", expanded: true })).toBeTruthy()
  expect(await projectSessions().findByRole("link", { name: "Analysis", current: "page" })).toBeTruthy()
  expect(history().getByTitle("Research")).toBeTruthy()
  expect(updateThread).toHaveBeenCalledWith("thread-1", { project_id: "proj-1" })

  fireEvent.click(projectSessions().getByRole("button", { name: "Session actions: Analysis" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Add to project" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Design" }))
  expect(await screen.findByRole("button", { name: "Design", expanded: true })).toBeTruthy()
  expect(document.getElementById("project-threads-proj-1")).toBeNull()
  expect(await projectSessions().findByRole("link", { name: "Analysis", current: "page" })).toBeTruthy()
  expect(history().getByRole("link", { name: "Analysis", current: "page" }).getAttribute("href")).toBe("/c/thread-1")
  expect(threads[0]).toMatchObject({ thread_id: "thread-1", project_id: "proj-2", workdir_path: folder })
  view.unmount()
  mount()
  expect(await history().findByRole("link", { name: "Analysis" })).toBeTruthy()
  expect(await history().findByTitle("Design")).toBeTruthy()
})

it("keeps an older moved thread visible in both lists and deduplicates subsequent pages", async () => {
  const newer = { ...threads[0], thread_id: "newer", project_id: "proj-1", title: "Newer" }
  vi.mocked(listThreads).mockImplementation(async (options) => {
    if (options?.pinned) return { items: [], next_cursor: null }
    if (options?.cursor) return { items: [...threads], next_cursor: null }
    return { items: [newer], next_cursor: "older" }
  })
  mount()
  fireEvent.click(await history().findByRole("button", { name: "Load more" }))
  await menu("Session actions: Analysis")
  fireEvent.click(await screen.findByRole("menuitem", { name: "Add to project" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Research" }))
  await screen.findByRole("button", { name: "Research", expanded: true })
  await projectSessions().findByRole("link", { name: "Newer" })
  for (const scope of [history(), projectSessions()]) {
    expect(scope.getByRole("link", { name: "Analysis" })).toBeTruthy()
    fireEvent.click(scope.getByRole("button", { name: "Load more" }))
    await waitFor(() => expect(scope.queryByRole("button", { name: "Load more" })).toBeNull())
    expect(scope.getAllByRole("link", { name: "Analysis" })).toHaveLength(1)
  }
})

it("keeps the source and selection on a rejected project change", async () => {
  vi.mocked(updateThread).mockRejectedValueOnce(new Error("Project unavailable"))
  mount()
  await menu("Session actions: Analysis")
  fireEvent.click(await screen.findByRole("menuitem", { name: "Add to project" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Research" }))
  expect(await history().findByRole("alert")).toHaveProperty("textContent", "Project unavailable")
  expect(history().getByRole("link", { name: "Analysis" })).toBeTruthy()
  expect(screen.getByRole("button", { name: "Research", expanded: false })).toBeTruthy()
})

it("shows a failed pin in place and keeps the original session", async () => {
  vi.mocked(updateThread).mockRejectedValueOnce(new Error("Save failed"))
  mount()
  await menu("Session actions: Analysis")
  fireEvent.click(await screen.findByRole("menuitem", { name: "Pin" }))
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Save failed")
  expect(screen.getByRole("link", { name: "Analysis" })).toBeTruthy()
  expect(screen.queryByRole("button", { name: "Unpin Analysis" })).toBeNull()
})

it("keeps sidebar session lists stable without redundant fetches when clicking between chats", async () => {
  threads = [
    threads[0],
    {
      ...threads[0],
      thread_id: "thread-2",
      title: "Follow-up",
    },
  ]
  render(
    <MemoryRouter initialEntries={["/c/thread-1"]}>
      <SidebarProvider>
        <Routes>
          <Route
            path="/c/:threadId"
            element={
              <AppSidebar
                onSearch={vi.fn()}
                onProfile={vi.fn()}
                onSettings={vi.fn()}
              />
            }
          />
        </Routes>
      </SidebarProvider>
    </MemoryRouter>,
  )

  expect(await screen.findByRole("link", { name: "Analysis" })).toBeTruthy()
  const followUp = screen.getByRole("link", { name: "Follow-up" })
  const callsBeforeClick = vi.mocked(listThreads).mock.calls.length

  fireEvent.click(followUp)
  expect(followUp.getAttribute("aria-current")).toBe("page")
  expect(vi.mocked(listThreads).mock.calls.length).toBe(callsBeforeClick)
  expect(screen.queryByText("Loading…")).toBeNull()
})
