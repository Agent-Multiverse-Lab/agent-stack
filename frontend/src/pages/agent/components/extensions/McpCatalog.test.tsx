import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { getMcpSettings, saveMcpBinding } from "@/api/agent"
import { getMcpCatalog } from "@/api/mcp-catalog"
import { installBrowserStubs } from "@/test/browserStubs"
import { McpCatalog } from "./McpCatalog"

vi.mock("@/api/mcp-catalog", () => ({ getMcpCatalog: vi.fn() }))
vi.mock("@/api/agent", () => ({ getMcpSettings: vi.fn(), saveMcpBinding: vi.fn() }))

const writer = { id: "role-7", name: "Writer", enabled: true, all_servers: false }
const docs = {
  name: "docs", transport: "streamable_http" as const, tools: ["docs_read", "docs_index"],
  discovery_failed: false, agents: [writer],
}
const stats = { ...docs, name: "stats", tools: [], discovery_failed: true, agents: [] }
const catalog = { discovered_at: "2026-12-27T01:00:00Z", servers: [docs, stats] }

beforeEach(() => {
  installBrowserStubs()
  vi.stubGlobal("fetch", vi.fn())
  vi.mocked(getMcpCatalog).mockResolvedValue(catalog)
  vi.mocked(getMcpSettings).mockResolvedValue({
    servers: ["docs", "stats"], agents: [{ id: writer.id, name: writer.name, mcps: ["docs"] }],
  })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.resetAllMocks()
})

it("searches services, tool names and agent names or IDs and opens details entirely from one snapshot", async () => {
  render(<McpCatalog />)
  await screen.findByRole("button", { name: "stats" })
  const search = screen.getByRole("textbox", { name: "Search MCP services" })
  for (const value of ["  DOCS ", "index", "Writer", "role-7"]) {
    fireEvent.change(search, { target: { value } })
    expect(screen.getByRole("button", { name: "docs" })).toBeTruthy()
    expect(screen.queryByRole("button", { name: "stats" })).toBeNull()
  }
  fireEvent.change(search, { target: { value: "unknown" } })
  expect(screen.getByText("No matching MCP services")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Clear search" }))
  expect(screen.getByRole("button", { name: "stats" })).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "docs" }))
  const dialog = within(await screen.findByRole("dialog", { name: "docs" }))
  expect(dialog.getByText(writer.name)).toBeTruthy()
  expect(dialog.getByText(writer.id)).toBeTruthy()
  expect(dialog.getByText("docs_index")).toBeTruthy()
  fireEvent.change(dialog.getByRole("textbox", { name: "Search tools" }), { target: { value: "READ" } })
  expect(dialog.getByText("docs_read")).toBeTruthy()
  expect(dialog.queryByText("docs_index")).toBeNull()
  expect(getMcpCatalog).toHaveBeenCalledTimes(1)
  expect(getMcpSettings).not.toHaveBeenCalled()
  expect(fetch).not.toHaveBeenCalled()
})

it("keeps assignments read-only for ordinary users", async () => {
  render(<McpCatalog />)
  await screen.findByRole("button", { name: "docs" })
  fireEvent.click(screen.getByRole("button", { name: "By agent" }))
  await screen.findByText("Only administrators can change MCP assignments.")
  expect(screen.getByRole("heading", { name: writer.name })).toBeTruthy()
  expect(screen.queryByRole("checkbox")).toBeNull()
  expect(screen.queryByRole("button", { name: "Save changes" })).toBeNull()
  expect(saveMcpBinding).not.toHaveBeenCalled()
})

it("saves an admin assignment through the existing editor and reloads ownership on return", async () => {
  vi.mocked(saveMcpBinding).mockResolvedValue(["docs", "stats"])
  render(<McpCatalog isAdmin />)
  await screen.findByRole("button", { name: "docs" })
  fireEvent.click(screen.getByRole("button", { name: "By agent" }))
  fireEvent.click(await screen.findByRole("checkbox", { name: "stats" }))
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }))
  await waitFor(() => expect(saveMcpBinding).toHaveBeenCalledWith(writer.id, ["docs", "stats"]))
  vi.mocked(getMcpCatalog).mockResolvedValue({ ...catalog, servers: [docs, { ...stats, agents: [writer] }] })
  fireEvent.click(screen.getByRole("button", { name: "By server" }))
  fireEvent.click(await screen.findByRole("button", { name: "stats" }))
  const dialog = within(await screen.findByRole("dialog", { name: "stats" }))
  expect(dialog.getByText(writer.name)).toBeTruthy()
  expect(getMcpCatalog).toHaveBeenCalledTimes(2)
})

it("hides raw failures and lets the user retry and refresh an empty catalog", async () => {
  vi.mocked(getMcpCatalog)
    .mockRejectedValueOnce(new Error("sensitive upstream detail"))
    .mockResolvedValueOnce({ discovered_at: null, servers: [] })
  render(<McpCatalog />)
  await screen.findByText("Load failed")
  expect(screen.queryByText(/sensitive upstream detail/)).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  await screen.findByText("No MCP servers enabled")
  fireEvent.click(screen.getByRole("button", { name: "Refresh MCP services" }))
  await screen.findByRole("button", { name: "docs" })
  expect(getMcpCatalog).toHaveBeenCalledTimes(3)
})

it("keeps missing, empty and partial discovery distinct while refreshing the open service", async () => {
  const disabled = { ...writer, enabled: false, all_servers: true }
  const empty = { ...docs, tools: [], agents: [disabled] }
  vi.mocked(getMcpCatalog)
    .mockResolvedValueOnce({ discovered_at: null, servers: [empty] })
    .mockResolvedValueOnce({ ...catalog, servers: [empty] })
    .mockResolvedValueOnce({ ...catalog, servers: [{ ...docs, discovery_failed: true }] })

  render(<McpCatalog />)
  fireEvent.click(await screen.findByRole("button", { name: "docs" }))
  const dialog = within(await screen.findByRole("dialog", { name: "docs" }))
  expect(dialog.getByText("No discovery record")).toBeTruthy()
  expect(dialog.queryByText("No tools discovered")).toBeNull()
  expect(dialog.getByText("Disabled")).toBeTruthy()
  expect(dialog.getByText("All configured servers")).toBeTruthy()
  fireEvent.click(dialog.getByRole("button", { name: "Refresh MCP services" }))
  await dialog.findByText("No tools discovered")
  fireEvent.click(dialog.getByRole("button", { name: "Refresh MCP services" }))
  await dialog.findByText("Discovery error")
  expect(dialog.getByText("docs_read")).toBeTruthy()
  expect(dialog.getByText("Selected servers")).toBeTruthy()
  expect(getMcpCatalog).toHaveBeenCalledTimes(3)
  expect(fetch).not.toHaveBeenCalled()
})
