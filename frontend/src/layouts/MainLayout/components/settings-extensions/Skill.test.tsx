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
})
