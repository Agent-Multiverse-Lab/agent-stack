import { cleanup, fireEvent, render, screen, within } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { installBrowserStubs } from "@/test/browserStubs"
import { Skill } from "./Skill"
import { skillSuites } from "./skill-catalog"

const request = vi.fn()
const agents = [{ id: "LeaderAgent", name: "Leader", enabled: true }]
const [brief, audit] = skillSuites[0].entries

function reply(value: unknown, status = 200) {
  request.mockResolvedValueOnce(new Response(JSON.stringify(value), {
    status, headers: { "Content-Type": "application/json" },
  }))
}

function installed(slug: string) {
  return { slug, name: slug, description: "Existing skill", enabled: true, visibility: "shared",
    can_manage: false, revision: "rev-1", agent_slugs: ["LeaderAgent"], source_type: "upload" }
}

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

it("offers a distinct, installable manifest for every suite entry", () => {
  const entries = skillSuites.flatMap(({ entries }) => entries)
  expect(new Set(entries.map((entry) => entry.slug)).size).toBe(entries.length)
  for (const entry of entries) {
    expect(entry.slug).toMatch(/^am-[a-z0-9]+(?:-[a-z0-9]+)*$/)
    expect(entry.description.trim()).not.toBe("")
    expect(entry.content).toMatch(/\n---\n\n# .+\n\n1\. /)
  }
})

it("browses locally, previews exact Markdown and sends only the chosen skill through review", async () => {
  reply([])
  reply(agents)
  reply({
    id: "review", slug: audit.slug, description: audit.description, files: [], content: audit.content,
    expires_at: "2030-01-01T00:00:00Z", version: "1.0",
  }, 201)
  reply(installed(audit.slug), 201)
  reply([installed(audit.slug)])
  reply(agents)
  render(<Skill />)
  fireEvent.click(await screen.findByRole("button", { name: "Research and sources" }))
  const suite = within(await screen.findByRole("dialog", { name: "Research and sources" }))
  fireEvent.click(suite.getByRole("button", { name: "Preview Source audit" }))
  expect(suite.getByText((_, node) => node?.tagName === "PRE" && node.textContent === audit.content)).toBeTruthy()
  fireEvent.click(suite.getByRole("checkbox", { name: "Research brief" }))
  expect(request).toHaveBeenCalledTimes(2)
  fireEvent.click(suite.getByRole("button", { name: "Review installation (1)" }))
  const review = within(await screen.findByRole("dialog", { name: /am-source-audit/ }))
  expect(request).toHaveBeenCalledTimes(3)
  expect(request.mock.calls[2][0]).toBe("/api/skills/import/prepare")
  const file: File = request.mock.calls[2][1].body.get("file")
  expect(file.name).toBe(audit.slug + ".md")
  const reader = new FileReader()
  const content = new Promise((resolve) => { reader.onload = () => resolve(reader.result) })
  reader.readAsText(file)
  expect(await content).toBe(audit.content)
  expect(review.queryByRole("checkbox", { name: "Install as shared skill" })).toBeNull()
  fireEvent.click(review.getByRole("button", { name: "Confirm installation" }))
  await screen.findByText("Installed 1 of 2")
  expect(request.mock.calls[3][0]).toBe("/api/skills/personal/install-drafts/review/confirm")
  expect(request).toHaveBeenCalledTimes(6)
})

it("recovers a private catalog name collision without changing the agent or reinstalling a successful package", async () => {
  const alias = "notes-2026"
  const content = audit.content.replace("name: " + audit.slug, 'name: "notes-2026"')
  const roles = [...agents, { id: "Research", name: "Research", enabled: true }]
  const draft = { files: [], expires_at: "2030-01-01T00:00:00Z", version: "1.0" }
  const saved = (slug: string) => ({
    ...installed(slug), agent_slugs: ["Research"], visibility: "private", can_manage: true,
  })
  reply([])
  reply(roles)
  reply({ ...draft, ...brief, id: "first" }, 201)
  reply({ ...draft, ...audit, id: "taken" }, 201)
  reply(saved(brief.slug), 201)
  reply({ detail: "Name already taken" }, 409)
  reply({ ...draft, ...audit, slug: alias, content, id: "replacement" }, 201)
  reply(saved(alias), 201)
  reply([saved(brief.slug), saved(alias)])
  reply(roles)

  render(<Skill initialSearch="Research" isAdmin />)
  const click = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }))
  await click("Research and sources")
  await click("Review installation (2)")
  await click("Confirm installation")
  await screen.findByText("Name already taken")
  expect(screen.queryByRole("button", { name: "Change installation name for " + brief.slug })).toBeNull()
  await click("Change installation name for " + audit.slug)
  const rename = within(await screen.findByRole("dialog", { name: "Change installation name" }))
  const input = rename.getByRole("textbox", { name: "Installation name" })
  const prepare = rename.getByRole("button", { name: "Prepare again" })
  for (const value of [audit.slug, "", "Doc", "x--y", "-abc", "123-", "a".repeat(65)]) {
    fireEvent.change(input, { target: { value } })
    expect(prepare).toHaveProperty("disabled", true)
  }
  expect(request).toHaveBeenCalledTimes(6)
  fireEvent.change(input, { target: { value: alias } })
  fireEvent.click(prepare)
  expect(await screen.findByRole("textbox", { name: "SKILL.md" })).toHaveProperty("value", content)
  expect(request).toHaveBeenCalledTimes(7)
  expect(request.mock.calls[6][0]).toBe("/api/skills/import/prepare")
  const file: File = request.mock.calls[6][1].body.get("file")
  expect(file.name).toBe(alias + ".md")
  const reader = new FileReader()
  const actual = new Promise((resolve) => { reader.onload = () => resolve(reader.result) })
  reader.readAsText(file)
  expect(await actual).toBe(content)
  await click("Confirm installation")
  await screen.findByRole("button", { name: alias })
  expect(request.mock.calls[7][0]).toBe("/api/skills/personal/install-drafts/replacement/confirm")
  expect(JSON.parse(request.mock.calls[7][1].body)).toEqual({
    enabled: true, agent_slugs: ["Research"], allowed_uids: null,
  })
  expect(request).toHaveBeenCalledTimes(10)
})

it("does not offer rewriting for an upload named like a bundled package", async () => {
  reply([])
  reply(agents)
  reply({ ...audit, id: "upload", files: [], expires_at: "2030-01-01T00:00:00Z" }, 201)
  render(<Skill />)
  await screen.findByText("No installed skills")
  const file = new File([audit.content], audit.slug + ".md")
  fireEvent.change(screen.getByLabelText("Skill package"), { target: { files: [file] } })
  await screen.findByRole("dialog", { name: /am-source-audit/ })
  expect(screen.queryByRole("button", { name: /Change installation name/ })).toBeNull()
})

it("finds a suite by skill slug and keeps already installed packages out of the new drafts", async () => {
  reply([installed(brief.slug), installed(audit.slug)])
  reply(agents)
  render(<Skill />)
  await screen.findByText("Installed 2 of 2")
  fireEvent.change(screen.getByRole("textbox", { name: "Search skills" }), { target: { value: audit.slug } })
  expect(screen.queryByRole("button", { name: "Documents and meetings" })).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Research and sources" }))
  const suite = within(await screen.findByRole("dialog"))
  expect(suite.getAllByText("Installed")).toHaveLength(2)
  const review = suite.getByRole("button", { name: "Review installation (0)" })
  expect(review.hasAttribute("disabled")).toBe(true)
  fireEvent.click(review)
  expect(request).toHaveBeenCalledTimes(2)
})
