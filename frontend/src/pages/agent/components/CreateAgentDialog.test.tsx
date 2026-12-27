import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import AgentPage from "@/pages/agent/AgentPage"
import { installBrowserStubs } from "@/test/browserStubs"

const user = { uid: "user", is_admin: true }
const source = { id: "Research", name: "Researcher", description: "Find evidence", internal_only: true, enabled: true }
const request = vi.fn<typeof fetch>()

vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ user }) }))
vi.mock("@/api/session", () => ({ getAccessToken: () => "offline" }))

beforeEach(() => {
  user.is_admin = true
  installBrowserStubs()
  vi.stubGlobal("fetch", request)
  request.mockResolvedValueOnce(Response.json([source]))
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  request.mockReset()
})

async function openDialog() {
  render(<MemoryRouter><AgentPage /></MemoryRouter>)
  fireEvent.click(await screen.findByRole("button", { name: "New agent" }))
  return within(await screen.findByRole("dialog"))
}

function change(label: string, value: string) {
  fireEvent.change(screen.getByRole("textbox", { name: label }), { target: { value } })
}

it("keeps creation out of the non-admin directory", async () => {
  user.is_admin = false
  render(<MemoryRouter><AgentPage /></MemoryRouter>)
  await screen.findByRole("article", { name: source.name })
  expect(screen.queryByRole("button", { name: "New agent" })).toBeNull()
})

it("validates IDs and refreshes the unfiltered directory after a new shared agent is created", async () => {
  const agent = { id: "review", name: "Reviewer", description: "", internal_only: false, enabled: true }
  request.mockResolvedValueOnce(Response.json(agent, { status: 201 })).mockResolvedValueOnce(Response.json([source, agent]))
  render(<MemoryRouter><AgentPage /></MemoryRouter>)
  await screen.findByRole("article", { name: source.name })
  change("Search agents", "Research")
  fireEvent.click(screen.getByRole("button", { name: "Internal 1" }))
  fireEvent.click(screen.getByRole("button", { name: "New agent" }))
  const dialog = within(await screen.findByRole("dialog"))
  const submit = dialog.getByRole<HTMLButtonElement>("button", { name: "Create" })
  expect(dialog.getByText(/All users can see/)).toBeTruthy()
  change("Agent name", "  Reviewer ")
  for (const invalid of ["Bad", "a/b", "settings"]) {
    change("Agent ID", invalid)
    expect(submit.disabled).toBe(true)
  }
  change("Agent ID", "review")
  for (const name of ["Public", "Enable agent"]) {
    const toggle = dialog.getByRole("switch", { name })
    expect(toggle.getAttribute("aria-checked")).toBe("false")
    fireEvent.click(toggle)
  }
  fireEvent.click(submit)
  expect(await screen.findByRole("article", { name: "Reviewer" })).toBeTruthy()
  expect(request).toHaveBeenCalledTimes(3)
  const [path, init] = request.mock.calls[1]
  expect(path).toBe("/api/agent")
  expect(init?.method).toBe("POST")
  expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer offline")
  expect(JSON.parse(String(init?.body))).toEqual({
    slug: "review", name: "Reviewer", description: "", enabled: true, internal_only: false, backend_id: "LeaderAgent",
  })
  expect(screen.queryByRole("dialog")).toBeNull()
})

it("opens a disabled copy from the card without writing and clears it on cancel", async () => {
  render(<MemoryRouter><AgentPage /></MemoryRouter>)
  fireEvent.click(await screen.findByRole("button", { name: "Actions for Researcher" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Create a copy" }))
  const copy = within(await screen.findByRole("dialog", { name: "New agent" }))
  expect(copy.getByDisplayValue("Copy of Researcher")).toBeTruthy()
  expect(copy.getByDisplayValue("research-copy")).toBeTruthy()
  expect(copy.getByRole("switch", { name: "Enable agent" }).getAttribute("aria-checked")).toBe("false")
  expect(copy.getByRole("switch", { name: "Public" }).hasAttribute("data-disabled")).toBe(true)
  fireEvent.click(copy.getByRole("button", { name: "Cancel" }))
  fireEvent.click(screen.getByRole("button", { name: "New agent" }))
  const fresh = within(await screen.findByRole("dialog", { name: "New agent" }))
  expect(fresh.getByRole<HTMLInputElement>("textbox", { name: "Agent ID" }).value).toBe("")
  expect(fresh.getByRole("combobox", { name: /Agent type/ })).toBeTruthy()
  expect(request).toHaveBeenCalledTimes(1)
})

it("copies by ID alone, locks visibility and keeps the draft on conflict", async () => {
  request.mockResolvedValueOnce(Response.json({ detail: "conflict" }, { status: 409 }))
  const dialog = await openDialog()
  fireEvent.click(dialog.getByRole("combobox", { name: /Copy from/ }))
  const option = await screen.findByRole("option", { name: /Researcher/ })
  fireEvent.pointerDown(option)
  fireEvent.click(option)
  const scope = dialog.getByRole("switch", { name: "Public" })
  expect(scope.hasAttribute("data-disabled")).toBe(true)
  expect(scope.getAttribute("aria-checked")).toBe("false")
  expect(dialog.queryByRole("combobox", { name: /Agent type/ })).toBeNull()
  fireEvent.click(dialog.getByRole("button", { name: "Create" }))
  expect((await dialog.findByRole("alert")).textContent).toMatch(/taken or reserved/)
  expect(request).toHaveBeenCalledTimes(2)
  expect(JSON.parse(String(request.mock.calls[1][1]?.body))).toEqual({
    slug: "research-copy", name: "Copy of Researcher", description: source.description, enabled: false, source_id: "Research",
  })
  expect(dialog.getByDisplayValue("Copy of Researcher")).toBeTruthy()
  change("Agent ID", "second-copy")
  expect(dialog.queryByRole("alert")).toBeNull()
})

it("blocks retries on unknown outcomes and refreshes the directory when closed", async () => {
  request.mockRejectedValueOnce(new TypeError("offline")).mockResolvedValueOnce(Response.json([source]))
  const dialog = await openDialog()
  change("Agent ID", "draft")
  change("Agent name", "Draft")
  const submit = dialog.getByRole<HTMLButtonElement>("button", { name: "Create" })
  fireEvent.click(submit)
  expect((await dialog.findByRole("alert")).textContent).toMatch(/could not be confirmed/)
  expect(submit.disabled).toBe(true)
  fireEvent.click(dialog.getByRole("button", { name: "Close" }))
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3))
  expect(request.mock.calls[2][1]?.method).toBe("GET")
})
