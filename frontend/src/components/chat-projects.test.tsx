import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router"

import { createProject, deleteProject, listProjects, updateProject, type ProjectResponse } from "@/api/project"
import { listThreads, updateThread, type ThreadMetadataResponse } from "@/api/thread"
import { AppSidebar } from "@/components/app-sidebar"
import { SidebarProvider } from "@/components/ui/sidebar"
import { installBrowserStubs } from "@/test/browserStubs"

vi.mock("@/api/project", () => ({ createProject: vi.fn(), deleteProject: vi.fn(), listProjects: vi.fn(), updateProject: vi.fn() }))
vi.mock("@/api/workspace", () => ({
  WORKSPACE_ROOT: "/home/user/workspace",
  listWorkspace: async (_thread: string, path: string) => ({
    path, entries: path === "/home/user/workspace" ? [{ name: "Reports", path: path + "/Reports", kind: "directory" }] : [],
  }),
}))
vi.mock("@/api/thread", () => ({ listThreads: vi.fn(), updateThread: vi.fn(), renameThread: vi.fn(), deleteThread: vi.fn() }))
vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ accessToken: "test-token", user: null, logout: vi.fn() }) }))

let projects: ProjectResponse[]
let threads: ThreadMetadataResponse[]
const now = "2026-11-13T00:00:00Z"

beforeEach(() => {
  installBrowserStubs()
  projects = [{ project_id: "proj-1", directory_mode: "linked", workdir_path: "Research", name: "Research", pinned: false, pinned_at: null, created_at: now, updated_at: now }]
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
    const project: ProjectResponse = { project_id: "proj-2", directory_mode: "linked", workdir_path: "Reports", name, pinned: false, pinned_at: null, created_at: now, updated_at: now }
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

function mount() {
  return render(<MemoryRouter><SidebarProvider><AppSidebar onSearch={vi.fn()} onProfile={vi.fn()} onSettings={vi.fn()} /></SidebarProvider></MemoryRouter>)
}

async function menu(name: string) {
  fireEvent.click(await screen.findByRole("button", { name }))
}

it("creates and renames projects, then archives a project with its sessions", async () => {
  threads[0].project_id = "proj-1"
  mount()
  await menu("Project actions")
  fireEvent.click(await screen.findByRole("menuitem", { name: "New project" }))
  fireEvent.change(screen.getByRole("textbox", { name: "Project name" }), { target: { value: "Release" } })
  fireEvent.click(await screen.findByRole("button", { name: "Reports" }))
  fireEvent.click(screen.getByRole("button", { name: "Save" }))
  expect(createProject).toHaveBeenCalledWith("Release", "Reports", expect.any(String))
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
  fireEvent.change(screen.getByRole("textbox", { name: "Project name" }), { target: { value: "Roadmap" } })
  fireEvent.click(await screen.findByRole("button", { name: "Reports" }))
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

it("starts a project chat and keeps existing bindings immutable", async () => {
  mount()
  fireEvent.click(await screen.findByRole("button", { name: "Research" }))
  const group = document.getElementById("project-threads-proj-1") as HTMLElement
  expect(within(group).getByRole("link", { name: "New chat in Research" }).getAttribute("href")).toBe("/?project=proj-1")
  await menu("Session actions: Analysis")
  expect(screen.queryByRole("menuitem", { name: "Add to project" })).toBeNull()
  expect(screen.queryByRole("menuitem", { name: "Remove from project" })).toBeNull()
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
