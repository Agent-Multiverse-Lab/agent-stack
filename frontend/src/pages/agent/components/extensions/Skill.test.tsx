import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { createMemoryRouter, RouterProvider } from "react-router"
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
  vi.restoreAllMocks()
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

function draft(slug: string) {
  return { id: "draft-" + slug, slug, description: "Check data", version: "2", expires_at: "2030-01-01T01:00:00Z",
    files: ["scripts/run.py"], content_hash: "b".repeat(64),
    content: [
      "---", "name: " + slug, "description: Check data", "tool_dependencies: [search_web, python]",
      "mcp_dependencies:", "  - calendar", "skill_dependencies: [notes]", "---", "Instructions",
    ].join("\n") }
}

it("previews declared dependencies, digest and all package paths without installing an existing slug", async () => {
  const pkg = draft(item.slug)
  reply([item])
  reply(agents)
  reply(pkg, 201)
  render(<Skill />)
  await screen.findByRole("button", { name: item.name })
  fireEvent.change(screen.getByLabelText("Skill package"), { target: { files: [new File(["content"], "data-check.zip")] } })
  const dialog = within(await screen.findByRole("dialog"))
  expect(dialog.getByText("Package files (2)")).toBeTruthy()
  expect(dialog.getByText("scripts/run.py")).toBeTruthy()
  expect(dialog.getByText("SKILL.md")).toBeTruthy()
  expect(dialog.getByText("SHA-256 · " + pkg.content_hash)).toBeTruthy()
  const dependencies = within(dialog.getByRole("region", { name: "Declared dependencies" }))
  expect(dependencies.getByText(/search_web, python/)).toBeTruthy()
  expect(dependencies.getByText(/calendar/)).toBeTruthy()
  expect(dependencies.getByText(/notes/)).toBeTruthy()
  expect(dialog.getByText(/Installation does not add tools/)).toBeTruthy()
  expect(dialog.getByText(/Already installed/)).toBeTruthy()
  expect(dialog.getByRole("button", { name: "Confirm installation" }).hasAttribute("disabled")).toBe(true)
  expect(request).toHaveBeenCalledTimes(3)
})

it("reviews multiple local drafts together, removes duplicates and retries only failed installations", async () => {
  reply([])
  reply(agents)
  reply(draft("first"), 201)
  reply({ ...draft("first"), id: "duplicate" }, 201)
  reply({ detail: "Invalid package" }, 422)
  reply(draft("second"), 201)
  reply(item, 201)
  reply({ detail: "Install failed" }, 503)
  reply(item, 201)
  reply([item])
  reply(agents)
  render(<Skill isAdmin />)
  await screen.findByText("No installed skills")
  const files = ["first.zip", "duplicate.zip", "second.zip"].map((name) => new File(["test"], name))
  fireEvent.change(screen.getByLabelText("Skill package"), { target: { files } })
  const dialog = within(await screen.findByRole("dialog", { name: "Review skill packages" }))
  const click = (name: string) => fireEvent.click(dialog.getByRole("button", { name }))
  expect(dialog.getAllByText(/Duplicate skill name/)).toHaveLength(2)
  expect(dialog.getByText(/Invalid package/)).toBeTruthy()
  expect(dialog.getByRole("button", { name: "Confirm installation" }).hasAttribute("disabled")).toBe(true)
  click("Remove duplicate.zip")
  click("Prepare again")
  await dialog.findByText(/Ready to install 2 of 2/)
  fireEvent.click(dialog.getByRole("checkbox", { name: "Install as shared skill" }))
  fireEvent.click(dialog.getByRole("checkbox", { name: "Limit access to selected users" }))
  fireEvent.change(dialog.getByRole("textbox", { name: "Allowed user IDs" }), { target: { value: "u1,u2" } })
  expect(request).toHaveBeenCalledTimes(6)
  click("Confirm installation")
  await dialog.findByText("Install failed")
  expect(dialog.getByText("Installed")).toBeTruthy()
  click("Confirm installation")
  await screen.findByRole("list", { name: "Installed skills" })
  const calls = request.mock.calls.slice(6, 9)
  expect(calls.map(([url]) => url)).toEqual(["first", "second", "second"].map((slug) =>
    "/api/skills/install-drafts/draft-" + slug + "/confirm"))
  for (const [, options] of calls) {
    expect(JSON.parse(options.body)).toEqual({ enabled: true, agent_slugs: ["LeaderAgent"], allowed_uids: ["u1", "u2"] })
  }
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

async function editInRouter() {
  reply([item])
  reply(agents)
  reply(item)
  const router = createMemoryRouter([
    { path: "/agent", element: <Skill /> },
    { path: "/knowledge", element: <p>Knowledge page</p> },
    { path: "/login", element: <p>Login page</p> },
  ], { initialEntries: ["/knowledge", "/agent?tab=skills"] })
  render(<RouterProvider router={router} />)
  fireEvent.click(await screen.findByRole("button", { name: item.name }))
  fireEvent.change(await screen.findByRole("textbox", { name: "SKILL.md" }), { target: { value: "Unsaved draft" } })
  return router
}

it("keeps the draft on a cancelled Back and proceeds to the original destination only on discard", async () => {
  const router = await editInRouter()
  await act(async () => { await router.navigate(-1) })
  const confirm = within(await screen.findByRole("dialog", { name: "Discard unsaved changes?" }))
  expect(router.state.location.pathname).toBe("/agent")
  fireEvent.click(confirm.getByRole("button", { name: "Keep editing" }))
  expect(await screen.findByDisplayValue("Unsaved draft")).toBeTruthy()
  await act(async () => { await router.navigate(-1) })
  fireEvent.click(await screen.findByRole("button", { name: "Discard changes" }))
  await screen.findByText("Knowledge page")
  expect(request).toHaveBeenCalledTimes(3)
})

it("does not block the login redirect once the session is cleared", async () => {
  const router = await editInRouter()
  localStorage.removeItem("au.access_token")
  await act(async () => { await router.navigate("/login", { replace: true }) })
  expect(await screen.findByText("Login page")).toBeTruthy()
  expect(screen.queryByText("Discard unsaved changes?")).toBeNull()
})

it("keeps reload available after exporting a conflicted skill and confirms before discarding the draft", async () => {
  const download = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {})
  reply([item])
  reply(agents)
  reply(item)
  reply({ detail: "Revision changed" }, 409)
  reply("archive")
  reply({ ...item, revision: "rev-2", content: "Updated elsewhere" })
  render(<Skill />)
  fireEvent.click(await screen.findByRole("button", { name: item.name }))
  const field = await screen.findByRole("textbox", { name: "SKILL.md" })
  fireEvent.change(field, { target: { value: "My edit" } })
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }))
  expect((await screen.findByRole("alert")).textContent).toContain("Revision changed")
  expect(JSON.parse(request.mock.calls[3][1].body)).toMatchObject({ expected_revision: "rev-1", content: "My edit" })
  expect((field as HTMLTextAreaElement).value).toBe("My edit")
  fireEvent.click(screen.getByRole("button", { name: "Export ZIP" }))
  await waitFor(() => expect(download).toHaveBeenCalledOnce())
  expect(request.mock.calls[4][0]).toBe("/api/skills/data-check/export")
  expect(screen.getByRole("alert").textContent).toContain("Revision changed")
  expect(screen.getByRole("button", { name: "Save changes" })).toHaveProperty("disabled", true)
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

async function openBatch() {
  render(<Skill />)
  const button = screen.getByRole("button", { name: "Manage skills in bulk" })
  await waitFor(() => expect(button.hasAttribute("disabled")).toBe(false))
  fireEvent.click(button)
  const dialog = within(await screen.findByRole("dialog", { name: "Manage skills in bulk" }))
  const click = (name: string) => fireEvent.click(dialog.getByRole("button", { name }))
  return { dialog, click }
}

it("limits bulk changes to manageable search results and skips unchanged skills", async () => {
  const other = { ...item, name: "Visible A", slug: "other", enabled: false }
  const shared = { ...item, name: "Visible B", slug: "shared", visibility: "shared" }
  reply([item, other, shared, { ...item, name: "Visible built-in", slug: "system", source_type: "builtin" },
    { ...shared, name: "Visible read-only", slug: "read-only", can_manage: false }])
  reply(agents)
  reply({ ...shared, enabled: false, revision: "v2" })
  render(<Skill />)
  await screen.findByRole("button", { name: item.name })
  fireEvent.change(screen.getByRole("textbox", { name: "Search skills" }), { target: { value: "Visible" } })
  fireEvent.click(screen.getByRole("button", { name: "Manage skills in bulk" }))
  const dialog = within(await screen.findByRole("dialog"))
  expect(dialog.getAllByRole("checkbox")).toHaveLength(2)
  const click = (name: string) => fireEvent.click(dialog.getByRole("button", { name }))
  click("Select all skills")
  click("Clear selection")
  fireEvent.click(dialog.getByRole("checkbox", { name: /^Visible A\b/ }))
  click("Invert selection")
  expect(dialog.getByRole("checkbox", { name: /^Visible B\b/ }).getAttribute("aria-checked")).toBe("true")
  expect(dialog.getByRole("checkbox", { name: /^Visible A\b/ }).getAttribute("aria-checked")).toBe("false")
  click("Select all skills")
  click("Disable skills")
  expect(dialog.getByText(/Changes apply to everyone with access/)).toBeTruthy()
  expect(request).toHaveBeenCalledTimes(2)
  click("Apply changes (1)")
  await dialog.findByText(/Updated 1 · Failed 0/)
  expect(request).toHaveBeenCalledTimes(3)
  expect(request.mock.calls[2][0]).toBe("/api/skills/shared")
  expect(JSON.parse(request.mock.calls[2][1].body)).toEqual({ expected_revision: item.revision, enabled: false })
})

it("adds agents without changing sharing and retries only reviewed failures against fresh revisions", async () => {
  const shared = { ...item, name: "Shared", slug: "shared", visibility: "shared", agent_slugs: ["Original"], enabled: false }
  const assigned = { ...item, name: "Assigned", slug: "assigned", agent_slugs: ["Child"] }
  const revoked = { ...shared, name: "Revoked", slug: "revoked" }
  const updated = { ...item, agent_slugs: ["LeaderAgent", "Child"], revision: "v2" }
  const latest = { ...shared, agent_slugs: ["Original", "AddedElsewhere"], revision: "s2" }
  reply([item, shared, assigned, revoked])
  reply(agents)
  reply(updated)
  reply({ detail: "Revision changed" }, 409)
  reply({ detail: "No permission" }, 403)
  reply({ detail: "Network down" }, 503)
  reply([updated, latest, assigned, { ...revoked, can_manage: false }])
  reply({ ...latest, agent_slugs: [...latest.agent_slugs, "Child"], revision: "s3" })
  const { dialog, click } = await openBatch()
  click("Select all skills")
  click("Assign to agents")
  fireEvent.click(dialog.getByRole("checkbox", { name: "Child agent" }))
  click("Apply changes (3)")
  await dialog.findByText("Updated 1 · Failed 2")
  expect(dialog.getByRole("alert").textContent).toContain("Revision changed")
  expect(dialog.getByRole("alert").textContent).toContain("No permission")
  expect(JSON.parse(request.mock.calls[2][1].body)).toEqual({ expected_revision: "rev-1", agent_slugs: ["LeaderAgent", "Child"] })
  expect(JSON.parse(request.mock.calls[3][1].body)).toEqual({ expected_revision: "rev-1", agent_slugs: ["Original", "Child"] })
  click("Review failed skills")
  await dialog.findByText("Network down")
  click("Review failed skills")
  await dialog.findByText(/Review the latest assignments/)
  expect(dialog.queryByRole("checkbox", { name: /^Revoked\b/ })).toBeNull()
  expect(dialog.getByRole("checkbox", { name: /^Shared\b/ }).getAttribute("aria-checked")).toBe("true")
  expect(dialog.getByRole("checkbox", { name: /^data-check\b/ }).getAttribute("aria-checked")).toBe("false")
  expect(request).toHaveBeenCalledTimes(7)
  click("Apply changes (1)")
  await dialog.findByText("Updated 1 · Failed 0")
  expect(request).toHaveBeenCalledTimes(8)
  expect(request.mock.calls[7][0]).toBe("/api/skills/shared")
  expect(JSON.parse(request.mock.calls[7][1].body)).toEqual({ expected_revision: "s2", agent_slugs: ["Original", "AddedElsewhere", "Child"] })
})

it("confirms only selected shared deletions and reconfirms failures with their latest revisions", async () => {
  const first = { ...item, slug: "shared-1", visibility: "shared" }
  const second = { ...first, slug: "shared-2" }
  reply([item, first, second, { ...first, slug: "readonly", can_manage: false }])
  reply(agents)
  request.mockResolvedValueOnce(new Response(null, { status: 204 }))
  reply({ detail: "Stale revision" }, 409)
  reply([item, { ...second, revision: "rev-2" }])
  request.mockResolvedValueOnce(new Response(null, { status: 204 }))
  const { dialog, click } = await openBatch()
  click("Select all skills")
  click("Delete shared skills")
  click("Review deletion (2)")
  const confirmation = within(await screen.findByRole("dialog", { name: /Permanently delete shared skills/ }))
  expect(confirmation.getByText("shared-1")).toBeTruthy()
  expect(confirmation.getByText("shared-2")).toBeTruthy()
  expect(confirmation.queryByText(item.slug)).toBeNull()
  expect(confirmation.queryByText("readonly")).toBeNull()
  fireEvent.click(confirmation.getByRole("button", { name: "Cancel" }))
  expect(request).toHaveBeenCalledTimes(2)
  click("Review deletion (2)")
  fireEvent.click(await screen.findByRole("button", { name: "Delete" }))
  await dialog.findByText("Deleted 1 · Failed 1")
  expect(dialog.getByRole("alert").textContent).toContain("Stale revision")
  click("Review failed skills")
  await dialog.findByText(/Review the latest assignments/)
  click("Review deletion (1)")
  expect(request).toHaveBeenCalledTimes(5)
  fireEvent.click(await screen.findByRole("button", { name: "Delete" }))
  await dialog.findByText("Deleted 1 · Failed 0")
  expect(request.mock.calls.filter(([, opts]) => opts.method === "DELETE").map(([url]) => url)).toEqual([
    "/api/skills/shared-1?expected_revision=rev-1", "/api/skills/shared-2?expected_revision=rev-1",
    "/api/skills/shared-2?expected_revision=rev-2",
  ])
})

it("prevents duplicate bulk requests and stops dispatch after leaving the page", async () => {
  const disabled = { ...item, enabled: false }
  reply([disabled, { ...disabled, name: "Second", slug: "second" }])
  reply(agents)
  let finish!: (response: Response) => void
  const pending = new Promise<Response>((resolve) => { finish = resolve })
  request.mockReturnValueOnce(pending)
  const { dialog, click } = await openBatch()
  click("Select all skills")
  click("Enable skills")
  click("Apply changes (2)")
  expect(dialog.getByRole("button", { name: "Saving..." }).hasAttribute("disabled")).toBe(true)
  expect(JSON.parse(request.mock.calls[2][1].body)).toEqual({ expected_revision: item.revision, enabled: true })
  cleanup()
  finish(new Response(JSON.stringify(item), { headers: { "Content-Type": "application/json" } }))
  await pending
  await new Promise((resolve) => setTimeout(resolve, 0))
  expect(request).toHaveBeenCalledTimes(3)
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
