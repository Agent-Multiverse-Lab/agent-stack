import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { createProject } from "@/api/project"
import { createWorkspaceDirectory, listSandboxWorkspace, type SandboxWorkspaceResponse } from "@/api/sandbox"
import { NewProjectDialog } from "@/components/new-project-dialog"
import { installBrowserStubs } from "@/test/browserStubs"

vi.mock("@/api/sandbox", () => ({
  WORKSPACE_ROOT: "/workspace",
  listSandboxWorkspace: vi.fn(),
  createWorkspaceDirectory: vi.fn(),
}))
vi.mock("@/api/project", () => ({ createProject: vi.fn(), listProjectHistory: vi.fn() }))
vi.mock("@/context/projects", () => ({ useProjects: () => ({ projects: [], refresh: vi.fn(), choose: vi.fn() }) }))

let folders: Record<string, string[]>

function directory(path: string): SandboxWorkspaceResponse {
  return {
    thread_id: "@personal", sandbox_id: "test", status: "running", path,
    entries: [...(folders[path] ?? []), "note.txt"].map((name) => ({
      path: `${path}/${name}`, name, kind: name === "note.txt" ? "file" : "directory", size: null, modified_at: "",
    })),
  }
}

beforeEach(() => {
  installBrowserStubs()
  folders = {
    "/workspace": ["Demo", "Design", ".config"],
    "/workspace/Demo": ["Notes", "Plans", ".local"],
  }
  vi.mocked(listSandboxWorkspace).mockImplementation(async (_, path = "/workspace") => directory(path))
})

afterEach(() => { cleanup(); vi.resetAllMocks(); vi.unstubAllGlobals() })

const button = (name: string) => screen.getByRole("button", { name })
const folder = (name: string, pressed = false) => screen.findByRole("button", { name, pressed })
const crumbs = () => within(screen.getByRole("navigation", { name: "Folder path" }))
const confirm = () => button("Create and select")

async function open() {
  const onClose = vi.fn()
  render(<NewProjectDialog source="folder" onClose={onClose} />)
  await folder("Demo")
  return onClose
}

it("shows siblings and children, navigates by breadcrumb and leaves a hidden subtree when hidden again", async () => {
  await open()
  expect(screen.getByText(/personal workspace on the server/)).toBeTruthy()
  expect(listSandboxWorkspace).toHaveBeenCalledWith("@personal", "/workspace", expect.any(AbortSignal))
  expect(screen.queryByText("note.txt")).toBeNull()
  expect(screen.queryByText(".config")).toBeNull()
  fireEvent.click(await folder("Demo"))
  await folder("Demo", true)
  expect((await folder("Design")).parentElement).not.toBe((await folder("Notes")).parentElement)
  fireEvent.click(await folder("Notes"))
  await folder("Notes", true)
  expect(screen.getByText("This folder is empty")).toBeTruthy()
  fireEvent.click(crumbs().getByRole("button", { name: "Demo" }))
  await folder("Notes")
  expect(screen.queryByText(".local")).toBeNull()
  fireEvent.click(button("Show hidden folders"))
  fireEvent.click(await folder(".local"))
  await folder(".local", true)
  fireEvent.click(button("Hide hidden folders"))
  await folder("Demo")
  expect(crumbs().getAllByRole("button")).toHaveLength(1)
  expect(confirm()).toHaveProperty("disabled", true)
})

it("matches typed prefixes, commits only an exact directory and restores the previous path on Escape", async () => {
  const close = await open()
  fireEvent.click(button("Edit folder path"))
  const input = screen.getByRole("textbox", { name: "Edit folder path" })
  fireEvent.change(input, { target: { value: "/Demo/no" } })
  await folder("Notes")
  expect(screen.queryByText("Plans")).toBeNull()
  fireEvent.keyDown(input, { key: "Enter" })
  expect(confirm()).toHaveProperty("disabled", true)
  fireEvent.change(input, { target: { value: "/Demo/Notes" } })
  fireEvent.keyDown(input, { key: "Enter" })
  await folder("Notes", true)
  expect(crumbs().getByText("Notes")).toBeTruthy()
  fireEvent.click(button("Edit folder path"))
  const edit = screen.getByRole("textbox")
  expect(edit).toHaveProperty("value", "/Demo/Notes/")
  fireEvent.change(edit, { target: { value: "/../.config/" } })
  await folder("Design")
  expect(vi.mocked(listSandboxWorkspace).mock.calls.some(([, path]) => path?.includes(".."))).toBe(false)
  fireEvent.keyDown(edit, { key: "Escape" })
  await folder("Notes", true)
  expect(close).not.toHaveBeenCalled()
  expect(confirm()).toHaveProperty("disabled", false)
})

it("selects a newly created folder, including a hidden one, and retries with the same project key", async () => {
  await open()
  vi.mocked(createWorkspaceDirectory).mockImplementation(async (path) => {
    folders["/workspace/Demo"].push(".new")
    return { path }
  })
  vi.mocked(createProject).mockRejectedValue(new Error("Save failed"))
  fireEvent.click(await folder("Demo"))
  await folder("Demo", true)
  fireEvent.click(button("New folder"))
  fireEvent.change(await screen.findByRole("textbox", { name: "Folder name" }), { target: { value: ".new" } })
  fireEvent.click(button("Create"))
  await folder(".new", true)
  expect(createWorkspaceDirectory).toHaveBeenCalledWith("/workspace/Demo/.new")
  expect(button("Hide hidden folders")).toBeTruthy()
  fireEvent.click(confirm())
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Save failed")
  expect(createProject).toHaveBeenCalledWith(".new", "Demo/.new", expect.any(String))
  fireEvent.click(confirm())
  await waitFor(() => expect(createProject).toHaveBeenCalledTimes(2))
  expect(vi.mocked(createProject).mock.calls[1]).toEqual(vi.mocked(createProject).mock.calls[0])
})

it("ignores an outdated lookup after the path changes", async () => {
  await open()
  let finishLookup!: (value: SandboxWorkspaceResponse) => void
  vi.mocked(listSandboxWorkspace).mockReturnValueOnce(new Promise((resolve) => { finishLookup = resolve }))
  fireEvent.click(button("Edit folder path"))
  const input = screen.getByRole("textbox")
  fireEvent.change(input, { target: { value: "/Demo/" } })
  await waitFor(() => expect(listSandboxWorkspace).toHaveBeenCalledTimes(2))
  const signal = vi.mocked(listSandboxWorkspace).mock.calls[1][2]
  fireEvent.change(input, { target: { value: "/Design" } })
  expect(signal?.aborted).toBe(true)
  await folder("Design", true)
  finishLookup(directory("/workspace"))
  fireEvent.keyDown(input, { key: "Enter" })
  await folder("Design", true)
  expect(crumbs().getByText("Design")).toBeTruthy()
  expect(screen.queryByText("Notes")).toBeNull()
})

it("blocks creation when the selected folder cannot be listed and offers a way back home", async () => {
  await open()
  vi.mocked(listSandboxWorkspace).mockRejectedValueOnce(new Error("Unavailable"))
  fireEvent.click(await folder("Demo"))
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Unavailable")
  expect(confirm()).toHaveProperty("disabled", true)
  fireEvent.click(button("Back to home folder"))
  await folder("Demo")
  expect(screen.queryByRole("alert")).toBeNull()
  expect(confirm()).toHaveProperty("disabled", true)
  expect(createProject).not.toHaveBeenCalled()
})
