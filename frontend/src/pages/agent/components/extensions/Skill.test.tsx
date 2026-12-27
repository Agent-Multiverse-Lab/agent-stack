import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { installBrowserStubs } from "@/test/browserStubs"
import { Skill } from "./Skill"

const request = vi.fn()
const item = {
  slug: "data-check", name: "data-check", description: "Check data", enabled: true, visibility: "private",
  source_type: "upload", version: "1", revision: "rev-1", agent_slugs: ["LeaderAgent"], can_manage: true,
  content: "---\nname: data-check\ndescription: Check data\n---\nRead input", files: ["scripts/run.py"], allowed_uids: null,
}
const agents = [{ id: "LeaderAgent", name: "Leader", enabled: true }, { id: "Child", name: "Child agent", enabled: true }]

beforeEach(() => {
  installBrowserStubs()
  localStorage.setItem("au.access_token", "test-only")
  vi.stubGlobal("fetch", request)
})
afterEach(() => {
  cleanup()
  localStorage.clear()
  vi.unstubAllGlobals()
  request.mockReset()
})

function reply(value: unknown, status = 200) {
  request.mockResolvedValueOnce(new Response(JSON.stringify(value), {
    status, headers: { "Content-Type": "application/json" },
  }))
}

it("imports a private draft only after confirmation, with the selected agent bindings", async () => {
  reply([])
  reply(agents)
  reply({ ...item, revision: undefined, id: "draft1", expires_at: "2026-12-14T09:00:00Z" }, 201)
  reply(item, 201)
  reply([item])
  reply(agents)
  render(<Skill />)
  await screen.findByText("No installed skills")
  fireEvent.change(screen.getByLabelText("Skill package"), { target: { files: [new File(["test"], "SKILL.md")] } })
  const preview = within(await screen.findByRole("dialog", { name: /data-check/ }))
  expect(request).toHaveBeenCalledTimes(3)
  expect(request.mock.calls[2][0]).toBe("/api/skills/import/prepare")
  expect(request.mock.calls[2][1].body.get("file").name).toBe("SKILL.md")
  expect(preview.queryByText("Install as shared skill")).toBeNull()
  fireEvent.click(preview.getByRole("checkbox", { name: "Child agent" }))
  fireEvent.click(preview.getByRole("button", { name: "Confirm installation" }))
  await screen.findByRole("list", { name: "Installed skills" })
  expect(request.mock.calls[3][0]).toBe("/api/skills/personal/install-drafts/draft1/confirm")
  expect(JSON.parse(request.mock.calls[3][1].body).agent_slugs).toEqual(["LeaderAgent", "Child"])
})

it("defaults new installations to the agent whose skill list was opened", async () => {
  reply([])
  reply(agents)
  reply({ ...item, revision: undefined, id: "draft", expires_at: "2026-12-14T09:00:00Z" }, 201)
  render(<Skill initialSearch="Child" />)
  await screen.findByText("No matching skills")
  fireEvent.change(screen.getByLabelText("Skill package"), { target: { files: [new File(["test"], "SKILL.md")] } })
  const dialog = within(await screen.findByRole("dialog", { name: /data-check/ }))
  expect(dialog.getByRole("checkbox", { name: "Child agent" }).getAttribute("aria-checked")).toBe("true")
  expect(dialog.getByRole("checkbox", { name: "Leader" }).getAttribute("aria-checked")).toBe("false")
})

it("rejects unsupported uploads locally and retries the same package without installing it", async () => {
  reply([])
  reply(agents)
  reply({ detail: "Temporary failure" }, 503)
  reply({ ...item, revision: undefined, id: "retry", expires_at: "2026-12-14T09:00:00Z" }, 201)
  render(<Skill />)
  await screen.findByText("No installed skills")
  const upload = (file: File) => fireEvent.change(screen.getByLabelText("Skill package"), { target: { files: [file] } })
  for (const file of [
    new File(["text"], "note.txt"), new File([], "SKILL.md"), new File([new Uint8Array(8 * 1024 * 1024 + 1)], "large.zip"),
  ]) {
    upload(file)
    expect(screen.getByRole("alert").textContent).toContain("8 MiB")
    expect(request).toHaveBeenCalledTimes(2)
  }
  upload(new File(["valid"], "retry.zip"))
  expect((await screen.findByRole("alert")).textContent).toContain("Temporary failure")
  fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  await screen.findByRole("dialog", { name: /data-check/ })
  expect(request).toHaveBeenCalledTimes(4)
  expect(request.mock.calls[3][0]).toBe("/api/skills/import/prepare")
  expect(request.mock.calls[3][1].body.get("file").name).toBe("retry.zip")
})

it("keeps a stale edit visible until the user explicitly reloads the latest revision", async () => {
  reply([item])
  reply(agents)
  reply(item)
  reply({ detail: "Revision changed" }, 409)
  reply({ ...item, revision: "rev-2", content: "Updated elsewhere" })
  render(<Skill />)
  fireEvent.click(await screen.findByRole("button", { name: item.name }))
  const field = await screen.findByRole("textbox", { name: "SKILL.md" })
  fireEvent.change(field, { target: { value: "My edit" } })
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }))
  expect((await screen.findByRole("alert")).textContent).toContain("Revision changed")
  expect(JSON.parse(request.mock.calls[3][1].body)).toMatchObject({ expected_revision: "rev-1", content: "My edit" })
  expect((field as HTMLTextAreaElement).value).toBe("My edit")
  fireEvent.click(screen.getByRole("button", { name: "Reload from server" }))
  const confirm = within(await screen.findByRole("dialog", { name: "Discard changes" }))
  expect((field as HTMLTextAreaElement).value).toBe("My edit")
  fireEvent.click(confirm.getByRole("button", { name: "Discard changes" }))
  await waitFor(() => expect(screen.getByDisplayValue("Updated elsewhere")).toBeTruthy())
})

it("makes a shared skill read only for a non-manager", async () => {
  const shared = { ...item, visibility: "shared", can_manage: false }
  reply([shared])
  reply(agents)
  reply(shared)
  render(<Skill />)
  fireEvent.click(await screen.findByRole("button", { name: item.name }))
  const dialog = within(await screen.findByRole("dialog", { name: /data-check/ }))
  expect(dialog.getByRole("textbox").hasAttribute("readonly")).toBe(true)
  expect(dialog.queryByRole("button", { name: "Save changes" })).toBeNull()
  expect(dialog.queryByRole("button", { name: "Delete skill" })).toBeNull()
  expect(dialog.queryByRole("button", { name: "New file" })).toBeNull()
  request.mockResolvedValueOnce(new Response("print('read only')"))
  fireEvent.click(dialog.getByRole("button", { name: "scripts/run.py" }))
  expect((await dialog.findByDisplayValue("print('read only')")).hasAttribute("readonly")).toBe(true)
})

it("keeps package drafts across file changes and submits only edited files in one revision", async () => {
  reply([item])
  reply(agents)
  reply(item)
  request.mockResolvedValueOnce(new Response("print('hello')"))
  reply({ detail: "Revision changed" }, 409)
  render(<Skill />)
  fireEvent.click(await screen.findByRole("button", { name: item.name }))
  const dialog = within(await screen.findByRole("dialog", { name: /data-check/ }))
  const edit = (name: string, value: string) =>
    fireEvent.change(dialog.getByRole("textbox", { name }), { target: { value } })
  edit("SKILL.md", "Updated manifest")
  fireEvent.click(dialog.getByRole("button", { name: "scripts/run.py" }))
  await dialog.findByDisplayValue("print('hello')")
  expect(request.mock.calls[3][0]).toBe("/api/skills/data-check/file?path=scripts%2Frun.py")
  edit("scripts/run.py", "print('updated')")
  fireEvent.click(dialog.getByRole("button", { name: "New file" }))
  for (const path of ["../test", "scripts/run.py", "scripts", "SKILL.md", "/tmp/guide.md"]) {
    edit("Relative file path", path)
    expect(dialog.getByRole("button", { name: "Create" }).hasAttribute("disabled")).toBe(true)
  }
  edit("Relative file path", "references/guide.md")
  fireEvent.click(dialog.getByRole("button", { name: "Create" }))
  edit("references/guide.md", "New guide")
  fireEvent.click(dialog.getByRole("button", { name: "SKILL.md" }))
  expect(dialog.getByDisplayValue("Updated manifest")).toBeTruthy()
  fireEvent.click(dialog.getByRole("button", { name: "Save changes" }))
  expect((await dialog.findByRole("alert")).textContent).toContain("Revision changed")
  expect(JSON.parse(request.mock.calls[4][1].body)).toEqual({
    expected_revision: item.revision,
    content: "Updated manifest",
    files: { "scripts/run.py": "print('updated')", "references/guide.md": "New guide" },
  })
  fireEvent.click(dialog.getByRole("button", { name: "scripts/run.py" }))
  expect(dialog.getByDisplayValue("print('updated')")).toBeTruthy()
  fireEvent.click(dialog.getByRole("button", { name: "references/guide.md" }))
  expect(dialog.getByDisplayValue("New guide")).toBeTruthy()
  expect(request).toHaveBeenCalledTimes(5)
})

it("does not edit binary files, and retries failed file reads without losing the manifest", async () => {
  reply([item])
  reply(agents)
  reply({ ...item, files: ["data & notes.bin"] })
  reply({ detail: "Failed to load package" }, 500)
  request.mockResolvedValueOnce(new Response(new Uint8Array([255, 0, 1])))
  render(<Skill />)
  fireEvent.click(await screen.findByRole("button", { name: item.name }))
  const dialog = within(await screen.findByRole("dialog", { name: /data-check/ }))
  fireEvent.click(dialog.getByRole("button", { name: "data & notes.bin" }))
  fireEvent.click(await dialog.findByRole("button", { name: "Retry" }))
  expect(await dialog.findByText(/Only UTF-8 text/)).toBeTruthy()
  expect(dialog.queryByRole("textbox")).toBeNull()
  expect(request.mock.calls[4][0]).toBe("/api/skills/data-check/file?path=data%20%26%20notes.bin")
  fireEvent.click(dialog.getByRole("button", { name: "SKILL.md" }))
  expect((dialog.getByRole("textbox") as HTMLTextAreaElement).value).toBe(item.content)
  expect(dialog.getByRole("button", { name: "Save changes" }).hasAttribute("disabled")).toBe(true)
})

it("cancels stale reads and confirms discarding only the selected file", async () => {
  reply([item])
  reply(agents)
  reply(item)
  request.mockReturnValueOnce(new Promise(() => {}))
  render(<Skill />)
  fireEvent.click(await screen.findByRole("button", { name: item.name }))
  const dialog = within(await screen.findByRole("dialog", { name: /data-check/ }))
  const click = (name: string) => fireEvent.click(dialog.getByRole("button", { name }))
  fireEvent.change(dialog.getByRole("textbox"), { target: { value: "Keep this edit" } })
  click("scripts/run.py")
  click("SKILL.md")
  expect(request.mock.calls[3][1].signal.aborted).toBe(true)
  click("New file")
  fireEvent.change(dialog.getByRole("textbox", { name: "Relative file path" }), { target: { value: "temp.md" } })
  click("Create")
  click("Discard file changes")
  const confirm = within(await screen.findByRole("dialog", { name: "Discard changes" }))
  expect(confirm.getByText("Discard unsaved changes to temp.md?")).toBeTruthy()
  fireEvent.click(confirm.getByRole("button", { name: "Discard changes" }))
  await waitFor(() => expect(dialog.queryByRole("button", { name: "temp.md" })).toBeNull())
  expect(dialog.getByDisplayValue("Keep this edit")).toBeTruthy()
  expect(request).toHaveBeenCalledTimes(4)
})

it("groups by scope, searches assigned agents, and only toggles manageable skills", async () => {
  const shared = { ...item, slug: "public", name: "Public", description: "LeaderAgent", visibility: "shared", can_manage: false, agent_slugs: ["Child"] }
  reply([shared, item])
  reply(agents)
  reply({ ...item, enabled: false, revision: "rev-2" })
  reply({ detail: "Revision changed" }, 409)
  render(<Skill initialSearch="LeaderAgent" />)
  await screen.findByRole("switch", { name: "Disable data-check" })
  expect(screen.queryByRole("button", { name: shared.name })).toBeNull()
  const search = screen.getByRole("textbox", { name: "Search skills" })
  fireEvent.change(search, { target: { value: "Child agent" } })
  expect(screen.getByRole("button", { name: shared.name })).toBeTruthy()
  expect(screen.queryByRole("switch")).toBeNull()
  fireEvent.change(search, { target: { value: "" } })
  expect(screen.getByText("Personal skills")).toBeTruthy()
  expect(screen.getByText("Shared skills")).toBeTruthy()
  fireEvent.click(screen.getByRole("switch", { name: "Disable data-check" }))
  fireEvent.click(await screen.findByRole("switch", { name: "Enable data-check" }))
  expect((await screen.findByRole("alert")).textContent).toContain("Revision changed")
  expect(JSON.parse(request.mock.calls[2][1].body)).toEqual({ expected_revision: "rev-1", enabled: false })
  expect(JSON.parse(request.mock.calls[3][1].body)).toEqual({ expected_revision: "rev-2", enabled: true })
  expect(screen.getByRole("switch", { name: "Enable data-check" }).getAttribute("aria-checked")).toBe("false")
})
