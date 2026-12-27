import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import type { ApiApp } from "@/api/api-apps"
import AgentPage from "@/pages/agent/AgentPage"
import { installBrowserStubs } from "@/test/browserStubs"

vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ user: { uid: "owner", is_admin: false } }) }))
vi.mock("@/api/session", () => ({ getAccessToken: () => "offline" }))

const base = "/api/api-apps"
const fixture: ApiApp = {
  id: "app01", name: "Support", agent_id: "public", model_spec: "local:stub", enabled: true, input_count: 7,
  keys: [{ id: "key01", name: "service", valid: true, suffix: "abcdef", created_at: "", expires_at: null, revoked_at: null }],
  users: [{ id: 1, external_id: "alice", enabled: true, created_at: "", input_count: 7 }],
}
const agent = { id: "public", name: "Public role", enabled: true, internal_only: false, description: "" }
let apps: ApiApp[]
let mutate: (method: string, path: string, body: unknown) => Response
const requests: unknown[] = []

beforeEach(() => {
  apps = [structuredClone(fixture)]
  requests.length = 0
  installBrowserStubs()
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer offline")
    if (url === "/api/agent") return Response.json([agent, { ...agent, id: "private", name: "Hidden", internal_only: true }])
    if (url === "/api/models?category=chat") return Response.json({ data: { local: {
      provider_id: "local", models: [{ category: "chat", model_id: "stub" }],
    } } })
    if (init.method === "GET" && url === base) return Response.json(apps)
    const body = init.body ? JSON.parse(String(init.body)) : undefined
    requests.push([init.method, url, body])
    return mutate(init.method ?? "", url, body)
  })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function open() {
  render(<MemoryRouter initialEntries={["/agent?tab=integration"]}><AgentPage /></MemoryRouter>)
}

async function dialog(name: string) {
  fireEvent.click(await screen.findByRole("button", { name }))
  return within(await screen.findByRole("dialog"))
}

it("creates a bound app using public agents and enabled models only", async () => {
  apps = []
  mutate = () => {
    apps = [fixture]
    return Response.json({ id: fixture.id }, { status: 201 })
  }
  open()
  await screen.findByText("No apps yet")
  const form = await dialog("New app")
  fireEvent.change(form.getByLabelText("App name"), { target: { value: "Support" } })
  for (const [label, choice] of [[/Public agent/, /Public role/], [/Chat model/, /local:stub/]]) {
    fireEvent.click(form.getByRole("combobox", { name: label }))
    const option = await screen.findByRole("option", { name: choice })
    expect(screen.queryByText(/Hidden/)).toBeNull()
    fireEvent.pointerDown(option)
    fireEvent.click(option)
  }
  fireEvent.click(form.getByRole("button", { name: "Create" }))
  expect(await screen.findByRole("heading", { name: "Support" })).toBeTruthy()
  expect(requests).toEqual([["POST", base, { name: "Support", agent_id: "public", model_spec: "local:stub" }]])
})

it("registers an ID, filters end users and applies the server status", async () => {
  mutate = method => {
    if (method === "POST") apps[0].users.push({ ...fixture.users[0], id: 2, external_id: "bob", input_count: 0 })
    else apps[0].users[1].enabled = false
    return new Response(null, { status: 204 })
  }
  open()
  const form = await dialog("Register end user")
  const register = form.getByRole<HTMLButtonElement>("button", { name: "Register end user" })
  fireEvent.change(form.getByLabelText("End user ID"), { target: { value: " bob" } })
  expect(register.disabled).toBe(true)
  fireEvent.change(form.getByLabelText("End user ID"), { target: { value: "bob" } })
  fireEvent.click(register)
  await screen.findByText("bob")
  fireEvent.change(screen.getByLabelText("Find end user"), { target: { value: "bob" } })
  expect(screen.queryByText("alice")).toBeNull()
  const confirm = await dialog("Disable")
  fireEvent.click(confirm.getByRole("button", { name: "Disable" }))
  expect(await screen.findByRole("button", { name: "Enable" })).toBeTruthy()
  expect(requests).toEqual([
    ["POST", base + "/app01/users", { external_id: "bob" }],
    ["PATCH", base + "/app01/users/2", { enabled: false }],
  ])
})

it("shows the secret only in the issuance dialog and confirms rotation and permanent revocation", async () => {
  mutate = method => {
    if (method === "DELETE") {
      apps[0].keys[0].valid = false
      apps[0].keys[0].revoked_at = "2026-12-27"
      return new Response(null, { status: 204 })
    }
    return Response.json({ id: "key01", secret: "offline-secret" }, { status: 201 })
  }
  open()
  for (const action of ["Create app key", "Rotate", "Revoke"]) {
    const form = await dialog(action)
    if (action === "Create app key") {
      fireEvent.change(form.getByLabelText("Key name"), { target: { value: "service" } })
      fireEvent.change(form.getByRole("spinbutton"), { target: { value: "30" } })
    } else {
      expect(form.getByText(/…abcdef/)).toBeTruthy()
    }
    fireEvent.click(form.getByRole("button", { name: action }))
    if (action === "Revoke") break
    const issued = within(await screen.findByRole("dialog", { name: "Save your app key" }))
    expect(issued.getByText("offline-secret")).toBeTruthy()
    fireEvent.click(issued.getByRole("button", { name: "Close" }))
    await waitFor(() => expect(screen.queryByText("offline-secret")).toBeNull())
  }
  expect(await screen.findByText("Revoked")).toBeTruthy()
  expect(requests).toEqual([
    ["POST", base + "/app01/keys", { name: "service", days: 30 }],
    ["POST", base + "/app01/keys/key01/rotate", undefined],
    ["DELETE", base + "/app01/keys/key01", undefined],
  ])
  fireEvent.click(screen.getByRole("button", { name: "Python example" }))
  const snippet = screen.getByText(/os.environ\["AM_APP_KEY"\]/).textContent
  expect(screen.getByText("/api/app/v1/sessions/{session_id}/inputs/{input_id}/answers")).toBeTruthy()
  expect(snippet).toContain('review(result["pending_interaction"])')
  expect(snippet).toContain('input("Choose a number')
  expect(snippet).toContain('pending["waitpoint_id"]')
  expect(snippet).not.toContain("always_trust")
  expect(screen.queryByText(/offline-secret/)).toBeNull()
})

it("blocks blind retries after response loss and refreshes on close", async () => {
  mutate = () => { throw new TypeError("offline") }
  open()
  const form = await dialog("Rotate")
  const confirm = form.getByRole<HTMLButtonElement>("button", { name: "Rotate" })
  fireEvent.click(confirm)
  expect((await form.findByRole("alert")).textContent).toMatch(/Could not confirm/)
  expect(confirm.disabled).toBe(true)
  apps = []
  fireEvent.click(form.getAllByRole("button", { name: "Close" })[0])
  expect(await screen.findByText("No apps yet")).toBeTruthy()
})
