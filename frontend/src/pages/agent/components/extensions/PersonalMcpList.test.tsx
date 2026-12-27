import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { createMemoryRouter, RouterProvider } from "react-router"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { installBrowserStubs } from "@/test/browserStubs"
import { McpCatalog } from "./McpCatalog"
import { PersonalMcpList } from "./PersonalMcpList"

const request = vi.fn()
const base = "/api/mcp/personal"
const url = "https://docs.example.test/mcp"
const endpoints = { [url]: ["streamable_http", "oauth"] }
const server = {
  name: "Docs", slug: "docs", url, description: "", transport: "streamable_http", auth_mode: "bearer",
  api_key_header: null, credential_set: true, variables: { TENANT: "X-Tenant" },
  revision: "first", enabled: false, status: "untested", tools: [], checked_at: null,
}
const verified = { ...server, status: "connected", revision: "verified", tools: ["pmcp-docs_search"] }

beforeEach(() => {
  installBrowserStubs()
  localStorage.setItem("au.access_token", "test-access")
  vi.stubGlobal("fetch", request)
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} })
})

afterEach(() => {
  cleanup()
  localStorage.clear()
  sessionStorage.clear()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  request.mockReset()
})

function reply(data: unknown, status = 200) {
  request.mockResolvedValueOnce(new Response(status === 204 ? null : JSON.stringify(data), {
    status, headers: { "content-type": "application/json" },
  }))
}

function show(entry = "/agent?tab=mcp", element = <PersonalMcpList />) {
  const router = createMemoryRouter([{ path: "/agent", element }], { initialEntries: [entry] })
  render(<RouterProvider router={router} />)
  return router
}

function click(name: string) {
  fireEvent.click(screen.getByRole("button", { name }))
}

function enter(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

it("opens personal connections from the MCP catalog and saves mapped variables only in the request", async () => {
  reply({ servers: [], discovered_at: null })
  reply({ endpoints, servers: [] })
  reply({ ...server, auth_mode: "none", credential_set: false }, 201)
  show(undefined, <McpCatalog />)
  await screen.findByText("No MCP servers enabled")
  click("My connections")
  await screen.findByText("No personal connections")
  click("Add personal MCP")
  await screen.findByRole("dialog")
  enter("Service name", "Docs")
  enter("Service ID", "docs")
  click("Add variable")
  enter("Variable name", "tenant")
  enter("Request header", "X-Tenant")
  enter("Variable value", "test-tenant-value")
  expect(screen.getByLabelText("Variable value").getAttribute("type")).toBe("password")
  click("Show variable")
  expect(screen.getByLabelText("Variable value").getAttribute("type")).toBe("text")
  click("Hide variable")
  click("Save")
  await screen.findByText("Connection not tested")
  expect(request.mock.calls[2][0]).toBe(base)
  const init = request.mock.calls[2][1]
  expect(init.headers.get("Authorization")).toBe("Bearer test-access")
  expect(JSON.parse(init.body)).toEqual({
    name: "Docs", slug: "docs", url, description: "", transport: "streamable_http", auth_mode: "none",
    api_key_header: null, variables: { TENANT: "X-Tenant" }, values: { TENANT: "test-tenant-value" },
  })
  expect(document.body.innerHTML).not.toContain("test-tenant-value")
  expect(JSON.stringify([localStorage, sessionStorage])).not.toContain("test-tenant-value")
})

it("leaves saved values empty, rejects duplicate headers and never reflects failed response bodies", async () => {
  reply({ endpoints, servers: [server] })
  reply({ detail: "sensitive upstream detail" }, 409)
  reply({ ...server, name: "New name", revision: "updated" })
  show()
  await screen.findByText("Docs")
  click("Edit")
  const dialog = within(await screen.findByRole("dialog"))
  expect((dialog.getByLabelText("Variable value") as HTMLInputElement).value).toBe("")
  expect((dialog.getByLabelText("Bearer token") as HTMLInputElement).value).toBe("")
  enter("Service name", "New name")
  enter("Bearer token", "rotated-secret")
  click("Add variable")
  const fields = ["Variable name", "Request header", "Variable value"]
  for (const [index, value] of ["OTHER", "x-tenant", "other-value"].entries()) {
    fireEvent.change(dialog.getAllByLabelText(fields[index])[1], { target: { value } })
  }
  click("Save changes")
  await dialog.findByText("Use unique variable names and request headers.")
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.click(dialog.getAllByRole("button", { name: "Remove variable" })[1])
  click("Save changes")
  await dialog.findByText("Service changed or ID already used. Refresh and try again.")
  expect(document.body.innerHTML).not.toContain("sensitive upstream detail")
  expect(request.mock.calls[1][0]).toBe(base + "/docs")
  expect(request.mock.calls[1][1].method).toBe("PUT")
  expect(JSON.parse(request.mock.calls[1][1].body)).toMatchObject({
    name: "New name", credential: "rotated-secret", revision: "first", values: {}, variables: { TENANT: "X-Tenant" },
  })
  click("Save changes")
  await screen.findByText("New name")
  expect(document.body.innerHTML).not.toContain("rotated-secret")
})

it("retries real discovery, enables, disconnects and deletes only after confirmation", async () => {
  reply({ endpoints, servers: [server] })
  reply({ ...server, status: "failed", revision: "retry" })
  reply(verified)
  reply({ ...verified, enabled: true, revision: "active" })
  reply({ ...server, revision: "removed", credential_set: false, variables: {} })
  reply(null, 204)
  show()
  await screen.findByText("Docs")
  expect(screen.queryByRole("button", { name: "Enable" })).toBeNull()
  click("Test connection")
  await screen.findByRole("alert")
  click("Retry connection")
  await screen.findByText("pmcp-docs_search")
  click("Enable")
  await screen.findByRole("button", { name: "Disable" })
  click("Disconnect")
  const disconnect = within(await screen.findByRole("dialog", { name: "Disconnect Docs?" }))
  expect(request).toHaveBeenCalledTimes(4)
  fireEvent.click(disconnect.getByRole("button", { name: "Disconnect" }))
  await screen.findByRole("button", { name: "Set credential" })
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  click("Delete Docs?")
  const remove = within(await screen.findByRole("dialog", { name: "Delete Docs?" }))
  expect(request).toHaveBeenCalledTimes(5)
  fireEvent.click(remove.getByRole("button", { name: "Delete" }))
  await screen.findByText("No personal connections")
  expect(request.mock.calls.slice(1, 5).map(([path, options]) => [path, JSON.parse(options.body)])).toEqual([
    [base + "/docs/check", { revision: "first" }],
    [base + "/docs/check", { revision: "retry" }],
    [base + "/docs/control", { revision: "verified", action: "enable" }],
    [base + "/docs/control", { revision: "active", action: "disconnect" }],
  ])
  expect(request.mock.calls[5][0]).toBe(base + "/docs?revision=removed")
  expect(request.mock.calls[5][1].method).toBe("DELETE")
})

it("cleans the OAuth return URL, confirms once with current authentication, and reloads the server", async () => {
  sessionStorage.setItem("am.personal-mcp.oauth", JSON.stringify({ state: "nonce", revision: "auth", slug: "docs" }))
  const connected = { ...server, auth_mode: "oauth" }
  reply(connected)
  reply({ endpoints, servers: [connected] })
  const router = show("/agent?tab=mcp&personal=1&code=temporary&state=nonce")
  await screen.findByRole("button", { name: "Reauthorize" })
  expect(router.state.location.search).toBe("?tab=mcp&personal=1")
  expect(sessionStorage.length).toBe(0)
  expect(request.mock.calls.map(([path]) => path)).toEqual([base + "/docs/complete", base])
  expect(JSON.parse(request.mock.calls[0][1].body)).toEqual({ state: "nonce", code: "temporary", revision: "auth" })
})

it("blocks a foreign OAuth return and blocks a credential write after login changed", async () => {
  sessionStorage.setItem("am.personal-mcp.oauth", JSON.stringify({ state: "expected", revision: "auth", slug: "docs" }))
  reply({ endpoints, servers: [server] })
  show("/agent?tab=mcp&personal=1&code=temporary&state=wrong")
  await screen.findByText("Authorization was not completed. Authorize again to retry.")
  await screen.findByText("Docs")
  click("Edit")
  await screen.findByRole("dialog")
  enter("Bearer token", "rotated-secret")
  localStorage.setItem("au.access_token", "new-account")
  click("Save changes")
  await screen.findByText("Your session changed. Reload before trying again.")
  expect(request.mock.calls.map(([path]) => path)).toEqual([base])
})

it("shows removed endpoints as unavailable but keeps disconnection and deletion accessible", async () => {
  reply({ endpoints: {}, servers: [verified] })
  show()
  await screen.findByText("Endpoint unavailable. Edit the connection or disconnect.")
  expect(screen.getByRole("button", { name: "Add personal MCP" }).hasAttribute("disabled")).toBe(true)
  expect(screen.queryByRole("button", { name: "Enable" })).toBeNull()
  expect(screen.queryByText("pmcp-docs_search")).toBeNull()
  expect(screen.getByRole("button", { name: "Disconnect" })).toBeTruthy()
  expect(screen.getByRole("button", { name: "Delete Docs?" })).toBeTruthy()
})
