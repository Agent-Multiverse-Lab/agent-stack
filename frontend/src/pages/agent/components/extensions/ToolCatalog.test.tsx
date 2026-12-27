import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import i18n from "@/i18n"
import AgentPage from "@/pages/agent/AgentPage"
import { installBrowserStubs } from "@/test/browserStubs"
import { ToolCatalog } from "./ToolCatalog"

vi.mock("@/context/AuthContext", () => ({
  useAuth: () => ({ user: { uid: "member", is_admin: false } }),
}))

const request = vi.fn()
const search = {
  name: "Web search", slug: "web_search", category: "knowledge", description: "Find pages by keyword",
  tags: ["web", "research", "third tag"], config_guide: "Set TAVILY_API_KEY on the server.\nRestart the API.",
  args: [
    { name: "query", type: "string", description: "Search phrase", required: true },
    { name: "limit", type: "integer | null", description: "Maximum results", required: false },
  ],
  metadata: { token: "private-token" },
}
const list = {
  name: "List agents", slug: "list_agents", category: "collaboration", description: "",
  tags: [], config_guide: "", args: [],
}

beforeEach(() => {
  installBrowserStubs()
  localStorage.setItem("au.access_token", "test-only")
  vi.stubGlobal("fetch", request)
})

afterEach(async () => {
  cleanup()
  await i18n.changeLanguage("en")
  localStorage.clear()
  vi.unstubAllGlobals()
  request.mockReset()
})

function reply(data: unknown[]) {
  request.mockResolvedValueOnce(Response.json({ success: true, data }))
}

it("loads the authenticated catalog only on the Tools tab and opens read-only details", async () => {
  request.mockResolvedValueOnce(Response.json([]))
  reply([search, list])
  render(<MemoryRouter><AgentPage /></MemoryRouter>)
  await screen.findByText("No agents yet")
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole("button", { name: "Tools" }))
  const card = await screen.findByRole("article", { name: "Web search" })
  const [path, options] = request.mock.calls[1]
  expect(path).toBe("/api/system/tools")
  expect(options.method).toBe("GET")
  expect(options.headers.get("Authorization")).toBe("Bearer test-only")
  expect(within(card).getByText("web_search")).toBeTruthy()
  expect(within(card).getByText("research")).toBeTruthy()
  expect(within(card).queryByText("third tag")).toBeNull()
  const trigger = within(card).getByRole("button")
  trigger.focus()
  fireEvent.click(trigger)
  const dialog = await screen.findByRole("dialog", { name: "Web search" })
  const details = within(dialog)
  expect(details.getByText("third tag")).toBeTruthy()
  expect(details.getByText(/TAVILY_API_KEY/).textContent).toBe(search.config_guide)
  expect(details.getByText("Knowledge")).toBeTruthy()
  const parameters = within(details.getByRole("table", { name: "Parameters" }))
  expect(parameters.getByRole("row", { name: /query.*Required.*string.*Search phrase/ })).toBeTruthy()
  expect(parameters.getByRole("row", { name: /limit.*Optional.*integer.*null.*Maximum results/ })).toBeTruthy()
  expect(document.body.textContent).not.toContain("private-token")
  expect(details.getAllByRole("button")).toEqual([details.getByRole("button", { name: "Close" })])
  fireEvent.keyDown(dialog, { key: "Escape", code: "Escape" })
  await waitFor(() => expect(document.activeElement).toBe(trigger))

  fireEvent.click(screen.getByRole("button", { name: "View List agents details" }))
  const next = within(await screen.findByRole("dialog", { name: "List agents" }))
  expect(next.getByText("No declared parameters")).toBeTruthy()
  expect(next.getByText("No description")).toBeTruthy()
  expect(next.getByText("None")).toBeTruthy()
  expect(next.queryByText("Configuration guide")).toBeNull()
  expect(request).toHaveBeenCalledTimes(2)
})

it("combines category and local searches, resets filters and refreshes the live categories", async () => {
  reply([search, list])
  reply([list])
  render(<ToolCatalog />)
  await screen.findByText("web_search")
  const input = screen.getByRole("textbox", { name: "Search tools" })
  for (const value of ["Web search", " WEB_SEARCH ", "keyword", "tavily_api_key", "third tag"]) {
    fireEvent.change(input, { target: { value } })
    expect(screen.getAllByRole("article")).toHaveLength(1)
    expect(screen.getByText("web_search")).toBeTruthy()
  }
  const category = screen.getByRole("combobox", { name: "Category" })
  async function chooseCategory(name: string) {
    fireEvent.click(category)
    const option = await screen.findByRole("option", { name })
    fireEvent.pointerDown(option)
    fireEvent.click(option)
  }
  await chooseCategory("Collaboration tools")
  expect(await screen.findByText("No matching tools")).toBeTruthy()
  fireEvent.click(await screen.findByRole("button", { name: "Clear filters" }))
  expect(screen.getAllByRole("article")).toHaveLength(2)
  await chooseCategory("Knowledge")
  await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(1))
  expect(screen.getByText("web_search")).toBeTruthy()
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole("button", { name: "Refresh tools" }))
  expect(await screen.findByText("list_agents")).toBeTruthy()
  expect(within(category).getByText("All categories")).toBeTruthy()
  expect(request).toHaveBeenCalledTimes(2)
})

it("keeps server errors private, supports retry and distinguishes an empty registry", async () => {
  await i18n.changeLanguage("zh-CN")
  request.mockResolvedValueOnce(Response.json({ detail: "private-token" }, { status: 500 }))
  reply([])
  render(<ToolCatalog />)
  expect((await screen.findByRole("alert")).textContent).toContain("加载工具失败")
  expect(document.body.textContent).not.toContain("private-token")
  fireEvent.click(screen.getByRole("button", { name: "重试" }))
  expect(await screen.findByText("暂无已注册工具")).toBeTruthy()
  expect(screen.queryByRole("alert")).toBeNull()
})

it("disables refresh during loading and aborts the catalog request when leaving", () => {
  request.mockReturnValueOnce(new Promise(() => {}))
  const { unmount } = render(<ToolCatalog />)
  expect(screen.getByRole("status").textContent).toContain("Loading")
  expect(screen.getByRole("button", { name: "Refresh tools" }).hasAttribute("disabled")).toBe(true)
  const { signal } = request.mock.calls[0][1]
  unmount()
  expect(signal.aborted).toBe(true)
})
