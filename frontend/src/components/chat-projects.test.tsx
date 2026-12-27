import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter, Route, Routes, useSearchParams } from "react-router"

import { createProject, deleteProject, listProjectHistory, listProjects, updateProject, type ProjectResponse } from "@/api/project"
import { listThreads, updateThread, type ThreadMetadataResponse } from "@/api/thread"
import { ProjectProvider } from "@/context/ProjectProvider"
import { NewChatProject } from "@/components/new-chat-project"
import { AppSidebar } from "@/components/app-sidebar"
import { SidebarProvider } from "@/components/ui/sidebar"
import { installBrowserStubs } from "@/test/browserStubs"

vi.mock("@/api/sandbox", () => ({
  WORKSPACE_ROOT: "/workspace",
  listSandboxWorkspace: async (_thread: string, path: string) => ({
    entries: (folders[path] ?? []).map((name) => ({ kind: "directory", name, path: `${path}/${name}` })),
  }),
}))
vi.mock("@/api/project", () => ({ createProject: vi.fn(), listProjectHistory: vi.fn(), deleteProject: vi.fn(), listProjects: vi.fn(), updateProject: vi.fn() }))
vi.mock("@/api/thread", () => ({ listThreads: vi.fn(), updateThread: vi.fn(), renameThread: vi.fn(), deleteThread: vi.fn() }))
vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ accessToken: "test-token", user: null, logout: vi.fn() }) }))

const folders: Record<string, string[]> = {
  "/workspace": ["Demo", "Release", "Roadmap"],
  "/workspace/Demo": ["Linked"],
  "/workspace/projects/20261226": ["abc123"],
}

let projects: ProjectResponse[]
let threads: ThreadMetadataResponse[]
const now = "2026-11-13T00:00:00Z"

beforeEach(() => {
  installBrowserStubs()
  projects = [{ project_id: "proj-1", name: "Research", pinned: false, pinned_at: null, created_at: now, updated_at: now }]
  threads = [{ thread_id: "thread-1", title: "Analysis", agent_id: "leader", metadata: {}, project_id: null, pinned: false, pinned_at: null, created_at: now, updated_at: now }]
  vi.mocked(listProjects).mockImplementation(async () => [...projects])
  vi.mocked(listThreads).mockImplementation(async (options) => ({
    items: threads.filter((thread) => (!options?.pinned || thread.pinned) && (!options?.unassigned || !projects.some((item) => item.project_id === thread.project_id)) && (options?.project_id === undefined || thread.project_id === options.project_id)),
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
    threads = threads.filter((thread) => thread.project_id !== projectId)
  })
})

afterEach(() => { cleanup(); vi.resetAllMocks(); vi.unstubAllGlobals() })

function Picker() {
  const [search] = useSearchParams()
  return <NewChatProject projectId={search.get("project") || undefined} disabled={false} />
}

function mount() {
  return render(<MemoryRouter><ProjectProvider><SidebarProvider>
    <AppSidebar onSearch={vi.fn()} onProfile={vi.fn()} onSettings={vi.fn()} />
    <main><Picker /></main>
  </SidebarProvider></ProjectProvider></MemoryRouter>)
}

async function menu(name: string) {
  fireEvent.click(await screen.findByRole("button", { name }))
}

async function confirmFolder(name: string) {
  await screen.findByRole("button", { name, pressed: true })
  const confirm = screen.getByRole("button", { name: "Create and select" })
  expect(confirm).toHaveProperty("disabled", false)
  fireEvent.click(confirm)
}

it("keeps new chat separate from returning to the last conversation via AM", async () => {
  mount()
  const newChat = screen.getByRole("link", { name: "New chat" })
  const session = await screen.findByRole("link", { name: "Analysis" })
  fireEvent.click(session)
  expect(newChat.hasAttribute("aria-current")).toBe(false)
  fireEvent.click(screen.getByRole("link", { name: "Agent" }))
  await menu("AM")
  fireEvent.click(await screen.findByRole("menuitem", { name: "Chat" }))
  expect(session.getAttribute("aria-current")).toBe("page")
  fireEvent.click(newChat)
  expect(newChat.getAttribute("aria-current")).toBe("page")
  expect(session.hasAttribute("aria-current")).toBe(false)
})

it("keeps the newly linked folder selected when starting another chat", async () => {
  mount()
  const composer = within(screen.getByRole("main"))
  await menu("Project actions")
  fireEvent.click(await screen.findByRole("menuitem", { name: "New project" }))
  await menu("Demo")
  await menu("Linked")
  await confirmFolder("Linked")
  expect(await composer.findByRole("button", { name: "Linked" })).toBeTruthy()
  expect(createProject).toHaveBeenCalledWith("Linked", "Demo/Linked", expect.any(String))
  const newChat = screen.getByRole("link", { name: "New chat" })
  fireEvent.click(newChat)
  expect(composer.getByRole("button", { name: "Linked" })).toBeTruthy()
  fireEvent.click(composer.getByRole("button", { name: "Linked" }))
  await menu("No project")
  expect(newChat.getAttribute("href")).toBe("/")
  fireEvent.click(newChat)
  expect(composer.getByRole("button", { name: "Select project" })).toBeTruthy()
})

it("starts a chat in the current session's project, independent of expanded folders", async () => {
  projects.push({ ...projects[0], name: "Design", project_id: "proj-2" })
  threads[0].project_id = "implicit-1"
  threads.push(
    { ...threads[0], thread_id: "a", title: "Notes", project_id: "proj-1" },
    { ...threads[0], thread_id: "b", title: "Sketch", project_id: "proj-2" },
  )
  mount()
  const newChat = screen.getByRole("link", { name: "New chat" })
  await menu("Design")
  await menu("Research")
  expect(newChat.getAttribute("href")).toBe("/")
  fireEvent.click(await screen.findByRole("link", { name: "Notes" }))
  expect(newChat.getAttribute("href")).toBe("/?project=proj-1")
  fireEvent.click(await screen.findByRole("link", { name: "Sketch" }))
  await menu("Design")
  fireEvent.click(newChat)
  expect(within(screen.getByRole("main")).getByRole("button", { name: "Design" })).toBeTruthy()
  fireEvent.click(await history().findByRole("link", { name: "Analysis" }))
  expect(newChat.getAttribute("href")).toBe("/")
  expect(updateThread).not.toHaveBeenCalled()
})

it("creates and renames projects, then archives its sessions when deleted", async () => {
  threads[0].project_id = "proj-1"
  mount()
  await menu("Project actions")
  fireEvent.click(await screen.findByRole("menuitem", { name: "New project" }))
  await menu("Release")
  await confirmFolder("Release")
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
  await waitFor(() => expect(screen.queryByRole("button", { name: "Research" })).toBeNull())
  expect(screen.queryByRole("link", { name: "Analysis" })).toBeNull()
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
  await menu("Roadmap")
  await confirmFolder("Roadmap")
  expect(await screen.findByRole("button", { name: "Roadmap", expanded: true })).toBeTruthy()

  const toggle = screen.getByRole("button", { name: "Projects" })
  const actionsButton = screen.getByRole("button", { name: "Project actions" })
  expect(toggle.parentElement).toBe(actionsButton.parentElement)
  expect(actionsButton.className).toContain("opacity-0")
  expect(actionsButton.className).toContain("group-hover/menu-item:opacity-100")

  expect(toggle.getAttribute("aria-expanded")).toBe("true")
  fireEvent.click(toggle)
  expect(toggle.getAttribute("aria-expanded")).toBe("false")
  expect(within(group).queryByRole("button", { name: "Roadmap" })).toBeNull()
  expect(screen.getByRole("button", { name: "Roadmap" })).toBeTruthy()
  fireEvent.click(toggle)
  expect(toggle.getAttribute("aria-expanded")).toBe("true")
  expect(within(group).getByRole("button", { name: "Roadmap" })).toBeTruthy()
})

it("starts a project chat directly from the folder row", async () => {
  mount()
  await menu("Start chat in Research")
  expect(screen.getByRole("button", { name: "Research", expanded: true })).toBeTruthy()
  const picker = within(screen.getByRole("main"))
  expect(picker.getByRole("button", { name: "Research" })).toBeTruthy()
  expect(screen.getByRole("link", { name: "New chat" }).getAttribute("href")).toBe("/?project=proj-1")
  expect(createProject).not.toHaveBeenCalled()
})

it("expands projects independently without repeating the new chat link", async () => {
  projects.push({ ...projects[0], name: "Design", project_id: "proj-2" })
  threads[0].project_id = "proj-1"
  threads.push({ ...threads[0], thread_id: "thread-2", project_id: "proj-2", title: "Sketch" })
  mount()
  await menu("Research")
  await menu("Design")
  expect(await screen.findByRole("link", { name: "Analysis" })).toBeTruthy()
  expect(await screen.findByRole("link", { name: "Sketch" })).toBeTruthy()
  expect(screen.getAllByRole("link", { name: /^New chat/ })).toHaveLength(1)
  await menu("Research")
  expect(screen.queryByRole("link", { name: "Analysis" })).toBeNull()
  expect(screen.getByRole("link", { name: "Sketch" })).toBeTruthy()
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

it("filters projects by name, keeps the actions and resets search after choosing a project", async () => {
  projects.push({ ...projects[0], project_id: "proj-2", name: "项目报告" })
  render(<MemoryRouter><ProjectProvider><Picker /></ProjectProvider></MemoryRouter>)
  await menu("Select project")
  const input = await screen.findByRole("searchbox", { name: "Search projects" })
  await waitFor(() => expect(document.activeElement).toBe(input))
  fireEvent.change(input, { target: { value: "missing" } })
  expect(await screen.findByText("No matching projects")).toBeTruthy()
  expect(screen.getByRole("button", { name: "No project", pressed: true })).toBeTruthy()
  expect(screen.getByRole("button", { name: "New project" })).toBeTruthy()
  expect(screen.getByRole("button", { name: "Add from chat history" })).toBeTruthy()
  fireEvent.change(input, { target: { value: "  sEaR  " } })
  expect(screen.getByRole("button", { name: "Research" })).toBeTruthy()
  expect(screen.queryByText("项目报告")).toBeNull()
  fireEvent.keyDown(input, { key: "Enter" })
  await menu("Research")
  const reopened = await screen.findByRole("searchbox")
  expect(reopened).toHaveProperty("value", "")
  expect(screen.getByRole("button", { name: "Research", pressed: true })).toBeTruthy()
  fireEvent.change(reopened, { target: { value: "报告" } })
  expect(screen.getByRole("button", { name: "项目报告", pressed: false })).toBeTruthy()
  await menu("No project")
  expect(await screen.findByRole("button", { name: "Select project" })).toBeTruthy()
  expect(updateThread).not.toHaveBeenCalled()
})

it("shows an empty project list without losing the option to create one", async () => {
  projects = []
  render(<MemoryRouter><ProjectProvider><Picker /></ProjectProvider></MemoryRouter>)
  await menu("Select project")
  expect(await screen.findByText("No projects yet")).toBeTruthy()
  await menu("New project")
  expect(await screen.findByRole("dialog", { name: "Choose project folder" })).toBeTruthy()
  expect(screen.queryByRole("textbox", { name: "Project name" })).toBeNull()
  expect(screen.getByRole("button", { name: "Create and select" })).toHaveProperty("disabled", true)
  await menu("Demo")
  await confirmFolder("Demo")
  expect(await screen.findByRole("button", { name: "Demo", expanded: false })).toBeTruthy()
  expect(createProject).toHaveBeenCalledWith("Demo", "Demo", expect.any(String))
})

it("reuses a history folder for a new project without mutating the original session", async () => {
  const folder = "projects/20261226/abc123"
  threads[0] = { ...threads[0], project_id: "implicit-1", workdir_path: folder }
  vi.mocked(listProjectHistory).mockResolvedValue({ items: [{ ...threads[0], workdir_path: folder }], has_more: false })
  const view = mount()
  const composer = within(screen.getByRole("main"))
  expect(await history().findByRole("link", { name: "Analysis" })).toBeTruthy()
  await menu("Select project")
  await menu("Add from chat history")
  fireEvent.click(await screen.findByRole("button", { name: /Analysis/ }))
  expect(screen.queryByRole("textbox", { name: "Project name" })).toBeNull()
  await confirmFolder("abc123")
  expect(await composer.findByRole("button", { name: "abc123" })).toBeTruthy()
  expect(createProject).toHaveBeenCalledWith("abc123", folder, expect.any(String))
  expect(updateThread).not.toHaveBeenCalled()
  expect(history().getByRole("link", { name: "Analysis" })).toBeTruthy()
  expect(projectSessions().queryByRole("link", { name: "Analysis" })).toBeNull()
  view.unmount()
  mount()
  expect(await history().findByRole("link", { name: "Analysis" })).toBeTruthy()
})

it("selects existing projects only for new chats and separates project sessions from history", async () => {
  threads.push({ ...threads[0], thread_id: "member", project_id: "proj-1", title: "Project chat" })
  mount()
  await history().findByRole("link", { name: "Analysis" })
  await menu("Select project")
  fireEvent.click(await screen.findByRole("button", { name: "Research", pressed: false }))
  expect(await screen.findByRole("link", { name: "Project chat" })).toBeTruthy()
  expect(history().queryByRole("link", { name: "Project chat" })).toBeNull()
  expect(listThreads).toHaveBeenCalledWith(expect.objectContaining({ unassigned: true }))
  expect(listThreads).toHaveBeenCalledWith(expect.objectContaining({ project_id: "proj-1", unassigned: false }))
  await menu("Session actions: Analysis")
  expect(screen.queryByRole("menuitem", { name: "Add to project" })).toBeNull()
  expect(updateThread).not.toHaveBeenCalled()
})

it("does not link a personal root or create a project on history lookup failure", async () => {
  vi.mocked(listProjectHistory).mockRejectedValueOnce(new Error("Unavailable")).mockResolvedValue({ items: [], has_more: false })
  mount()
  await menu("Project actions")
  fireEvent.click(await screen.findByRole("menuitem", { name: "Add from chat history" }))
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }))
  expect(await screen.findByText("No chats with a separate folder found.")).toBeTruthy()
  expect(createProject).not.toHaveBeenCalled()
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
      <ProjectProvider><SidebarProvider>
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
      </SidebarProvider></ProjectProvider>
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
