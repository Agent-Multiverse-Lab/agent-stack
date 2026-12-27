import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import type { SkillDetail } from "@/api/skill"
import { installBrowserStubs } from "@/test/browserStubs"
import { SkillEditor } from "./SkillEditor"

const request = vi.fn()
const item: SkillDetail = {
  slug: "data-check", name: "data-check", description: "Check data", enabled: true, visibility: "private",
  source_type: "upload", version: "1", revision: "rev-1", agent_slugs: [], can_manage: true,
  content: "saved", files: [], allowed_uids: null, content_hash: "current", updated_at: "2026-12-14T09:00:00Z",
}
const first = { version: "20261214-12345678", created_at: item.updated_at, content_hash: "old" }
const second = { ...first, version: "20261215-87654321", content_hash: "current" }
const path = "/api/skills/data-check/versions"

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
  request.mockResolvedValueOnce(new Response(status === 204 ? null : JSON.stringify(value), {
    status, headers: { "Content-Type": "application/json" },
  }))
}

function open(skill = item) {
  const onSaved = vi.fn()
  render(<SkillEditor item={skill} existingSlugs={[skill.slug]} onPrepare={vi.fn()} agents={[]} isAdmin={false} onClose={vi.fn()} onSaved={onSaved} onReload={vi.fn()} />)
  expect(request).not.toHaveBeenCalled()
  if (skill.can_manage && skill.source_type !== "builtin") fireEvent.click(button("Version history"))
  return onSaved
}

function button(name: string) {
  return screen.getByRole("button", { name })
}

it.each([{ ...item, can_manage: false, visibility: "shared" as const }, { ...item, source_type: "builtin" }])(
  "hides history for $visibility $source_type skills without version management", (skill) => {
    open(skill)
    expect(screen.queryByText("Version history")).toBeNull()
  },
)

it("loads on demand, retries a failed list and publishes only the saved revision", async () => {
  reply({ detail: "List failed" }, 500)
  reply({ revision: item.revision, versions: [] })
  reply(second, 201)
  reply({ revision: item.revision, versions: [second] })
  open()
  await screen.findByText("List failed")
  expect(button("Publish version").hasAttribute("disabled")).toBe(true)
  fireEvent.click(button("Refresh"))
  await screen.findByText("No published versions")
  fireEvent.click(button("Publish version"))
  await screen.findByText(second.version)
  expect(button("Already published").hasAttribute("disabled")).toBe(true)
  expect(request.mock.calls[2][0]).toBe(path)
  expect(request.mock.calls[2][1].method).toBe("POST")
  expect(JSON.parse(request.mock.calls[2][1].body)).toEqual({ expected_revision: item.revision })
})

it("refreshes after concurrent publication without locking an unchanged editor", async () => {
  reply({ revision: item.revision, versions: [] })
  reply({ detail: "Already published" }, 409)
  reply({ revision: item.revision, versions: [second] })
  open()
  await screen.findByText("No published versions")
  fireEvent.click(button("Publish version"))
  await screen.findByText(second.version)
  expect(screen.queryByRole("button", { name: "Reload from server" })).toBeNull()
  expect(button("Refresh").hasAttribute("disabled")).toBe(false)
})

it("blocks publication and restoration of dirty edits, and rejects a newer revision on refresh", async () => {
  reply({ revision: item.revision, versions: [first] })
  reply({ revision: "rev-new", versions: [second] })
  open()
  await screen.findByText(first.version)
  fireEvent.change(screen.getByRole("textbox", { name: "SKILL.md" }), { target: { value: "unsaved" } })
  expect(button("Publish version").hasAttribute("disabled")).toBe(true)
  expect(button("Restore").hasAttribute("disabled")).toBe(true)
  fireEvent.click(button("Refresh"))
  await screen.findByRole("button", { name: "Reload from server" })
  expect(screen.queryByText(second.version)).toBeNull()
  expect(screen.getByDisplayValue("unsaved")).toBeTruthy()
  expect(button("Save changes").hasAttribute("disabled")).toBe(true)
})

it("compares against the saved files and another snapshot without retaining the old diff", async () => {
  reply({ revision: item.revision, versions: [first, second] })
  reply({ files: [
    { path: "SKILL.md", status: "modified", diff: "@@ -1 +1 @@\n-old\n+new" },
    { path: "icon.png", status: "removed", binary: true },
    { path: "notes.md", status: "added", truncated: true },
  ] })
  reply({ files: [] })
  open()
  await screen.findByText(first.version)
  fireEvent.click(screen.getAllByRole("button", { name: "Compare" })[0])
  await screen.findByText("+new")
  expect(screen.getByText("Binary file")).toBeTruthy()
  expect(screen.getByText("Diff exceeds the preview limit.")).toBeTruthy()
  expect(request.mock.calls[1][0]).toBe(`${path}/${first.version}/compare?expected_revision=rev-1`)
  fireEvent.click(screen.getByRole("combobox", { name: "Compare with" }))
  fireEvent.keyDown(await screen.findByRole("option", { name: second.version }), { key: "Enter", code: "Enter" })
  await screen.findByText("No file changes")
  expect(screen.queryByText("+new")).toBeNull()
  expect(request.mock.calls[2][0]).toBe(`${path}/${first.version}/compare?expected_revision=rev-1&target=${second.version}`)
})

it("confirms version deletion and leaves the installed skill open", async () => {
  reply({ revision: item.revision, versions: [first] })
  reply(null, 204)
  reply({ revision: item.revision, versions: [] })
  const onSaved = open()
  await screen.findByText(first.version)
  fireEvent.click(button(`Delete version ${first.version}`))
  const dialog = within(await screen.findByRole("dialog", { name: /Delete 20261214/ }))
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.click(dialog.getByRole("button", { name: "Delete" }))
  await screen.findByText("No published versions")
  expect(request.mock.calls[1][0]).toBe(`${path}/${first.version}?expected_revision=rev-1`)
  expect(request.mock.calls[1][1].method).toBe("DELETE")
  expect(onSaved).not.toHaveBeenCalled()
})

it.each([200, 409])("confirms restoration and refreshes the skill list only after success (%s)", async (status) => {
  reply({ revision: item.revision, versions: [first] })
  reply(status === 200 ? { ...item, revision: "restored" } : { detail: "Revision changed" }, status)
  const onSaved = open()
  await screen.findByText(first.version)
  fireEvent.click(button("Restore"))
  const dialog = within(await screen.findByRole("dialog", { name: /Restore 20261214/ }))
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.click(dialog.getByRole("button", { name: "Restore" }))
  if (status === 200) {
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
  } else {
    await screen.findByRole("button", { name: "Reload from server" })
    expect(onSaved).not.toHaveBeenCalled()
    expect(screen.getByText(first.version)).toBeTruthy()
    expect(button("Restore").hasAttribute("disabled")).toBe(true)
  }
  expect(request.mock.calls[1][0]).toBe(`${path}/${first.version}/restore`)
  expect(JSON.parse(request.mock.calls[1][1].body)).toEqual({ expected_revision: item.revision })
})
