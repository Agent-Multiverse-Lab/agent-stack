import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter, Route, Routes, useLocation } from "react-router"

import { ApiError, apiClient } from "@/api/client"
import KnowledgePage from "@/pages/knowledge/KnowledgePage"
import { installBrowserStubs } from "@/test/browserStubs"

const root = "/api/knowledge/knowledge-bases"
const personal = { kb_id: "mine", name: "Personal", description: "", status: "active" }
const managed = {
  ...personal, kb_id: "managed", name: "Managed", is_managed: true, created_by: "owner",
  kb_type: "milvus", can_manage: true, supports_documents: true, supports_document_read: true
}
const shared = { ...managed, kb_id: "shared", name: "Read", can_manage: false }
const wiki = { ...managed, kb_id: "wiki", name: "Wiki", kb_type: "feishu", supports_documents: false }
const auth = { requiresAuth: true }

beforeEach(() => { installBrowserStubs() })
afterEach(() => { cleanup(); vi.restoreAllMocks() })

async function open() {
  render(<MemoryRouter><KnowledgePage /></MemoryRouter>)
  expect(await screen.findByRole("link", { name: /Personal/ })).toBeTruthy()
  expect(screen.queryByRole("link", { name: /Managed/ })).toBeNull()
  fireEvent.click(screen.getByRole("tab", { name: "Shared and managed" }))
}

it("falls back only on a management 403 and never exposes actions from a member response", async () => {
  const get = vi.spyOn(apiClient, "apiGet")
    .mockResolvedValueOnce([personal])
    .mockRejectedValueOnce(new ApiError("Denied", 403))
    .mockResolvedValueOnce({ knowledge_bases: [personal, managed] })
  await open()
  expect(await screen.findByText("Managed")).toBeTruthy()
  expect(get).toHaveBeenNthCalledWith(2, root, auth)
  expect(get).toHaveBeenNthCalledWith(3, root + "/accessible", auth)
  expect(get).toHaveBeenCalledTimes(3)
  expect(screen.queryByText("Personal")).toBeNull()
  expect(screen.queryByRole("link")).toBeNull()
  expect(screen.getByRole("button", { name: "Copy ID" })).toBeTruthy()
  for (const name of ["Create managed knowledge base", "Edit knowledge base", "Delete knowledge base", "Search", "Files", "Import", "MCP access"]) {
    expect(screen.queryByRole("button", { name })).toBeNull()
  }
})

it("shows a failed management request without treating it as a member identity", async () => {
  const get = vi.spyOn(apiClient, "apiGet")
    .mockResolvedValueOnce([personal])
    .mockRejectedValueOnce(new ApiError("Unavailable", 500))
  await open()
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Unavailable")
  expect(get).toHaveBeenCalledTimes(2)
})

function mockAdmin() {
  const results = { knowledge_bases: [personal, managed, shared, wiki] }
  return vi.spyOn(apiClient, "apiGet")
    .mockResolvedValueOnce([personal, managed])
    .mockResolvedValueOnce(results)
    .mockResolvedValueOnce({ kb_types: { milvus: {}, feishu: { create_params: { options: [
      { key: "feishu_user_token", type: "password", label: "Token", required: true },
      { key: "feishu_space_id", type: "text", label: "Space", required: true }
    ] } } } })
}

it("separates owned managed libraries, gates document operations and requires delete confirmation", async () => {
  const get = mockAdmin()
  const remove = vi.spyOn(apiClient, "apiDelete").mockResolvedValue(undefined)
  await open()
  await screen.findByText("Managed")
  expect(screen.getAllByRole("listitem")).toHaveLength(3)
  const reader = within(screen.getByText("Read").closest("li")!)
  expect(reader.getByRole("button", { name: "Files" })).toBeTruthy()
  expect(reader.queryByRole("button", { name: "Edit knowledge base" })).toBeNull()
  expect(reader.queryByRole("button", { name: "MCP access" })).toBeNull()
  expect(screen.getAllByRole("button", { name: "MCP access" })).toHaveLength(2)
  expect(screen.getAllByRole("button", { name: "Import" })).toHaveLength(1)
  const external = within(screen.getByText("Wiki").closest("li")!)
  expect(external.queryByRole("button", { name: "Files" })).toBeNull()
  fireEvent.click(external.getByRole("button", { name: "Delete knowledge base" }))
  expect(remove).not.toHaveBeenCalled()
  get.mockResolvedValueOnce({ knowledge_bases: [] }).mockResolvedValueOnce({ kb_types: {} })
  fireEvent.click(await screen.findByRole("button", { name: "Delete" }))
  await waitFor(() => expect(remove).toHaveBeenCalledWith(root + "/wiki", auth))
  expect(await screen.findByText("No shared collections yet")).toBeTruthy()
})

it("routes managed, read-only and external collections to the dedicated evaluation workspace", async () => {
  const get = mockAdmin()
  function Destination() {
    const location = useLocation()
    return <h1>{location.pathname + location.search}</h1>
  }

  render(<MemoryRouter initialEntries={["/knowledge"]}>
    <Routes>
      <Route path="/knowledge" element={<KnowledgePage />} />
      <Route path="/knowledge/:kbId" element={<Destination />} />
    </Routes>
  </MemoryRouter>)
  await screen.findByRole("link", { name: /Personal/ })
  fireEvent.click(screen.getByRole("tab", { name: "Shared and managed" }))
  await screen.findByText("Read")
  const evaluation = (name: string) => within(screen.getByText(name).closest("li")!).getByRole("link", { name: "Evaluation" })
  expect(evaluation("Managed").getAttribute("href")).toBe("/knowledge/managed?tab=evaluation")
  expect(evaluation("Wiki").getAttribute("href")).toBe("/knowledge/wiki?tab=evaluation")
  fireEvent.click(evaluation("Read"))
  expect(await screen.findByRole("heading", { name: "/knowledge/shared?tab=evaluation" })).toBeTruthy()
  expect(get).not.toHaveBeenCalledWith("/api/knowledge/bases/shared", auth)
})

it("keeps existing credentials and sharing untouched on a metadata edit", async () => {
  const get = mockAdmin()
  const put = vi.spyOn(apiClient, "apiFetch").mockResolvedValue(new Response("{}"))
  await open()
  const external = within((await screen.findByText("Wiki")).closest("li")!)
  fireEvent.click(external.getByRole("button", { name: "Edit knowledge base" }))
  const token = await screen.findByLabelText("Token")
  expect(token).toHaveProperty("type", "password")
  expect(token).toHaveProperty("value", "")
  fireEvent.change(screen.getByLabelText("Knowledge base name"), { target: { value: "New name" } })
  get.mockResolvedValueOnce({ knowledge_bases: [] }).mockResolvedValueOnce({ kb_types: {} })
  fireEvent.click(screen.getByRole("button", { name: "Save" }))
  await waitFor(() => expect(put).toHaveBeenCalledWith(root + "/wiki", expect.objectContaining({
    requiresAuth: true, method: "PUT", body: JSON.stringify({ name: "New name", description: "" })
  })))
})

async function selectOption(name: string) {
  const option = await screen.findByRole("option", { name })
  fireEvent.pointerDown(option, { pointerType: "mouse" })
  fireEvent.click(option)
}

it("creates a Feishu source with explicit v2 sharing and no embedding model", async () => {
  const get = mockAdmin()
  const post = vi.spyOn(apiClient, "apiPost").mockResolvedValue({})
  await open()
  const create = await screen.findByRole("button", { name: "Create managed knowledge base" })
  await waitFor(() => expect(create).toHaveProperty("disabled", false))
  get.mockResolvedValueOnce({}).mockResolvedValueOnce({ knowledge_bases: [] }).mockResolvedValueOnce({ kb_types: {} })
  fireEvent.click(create)
  fireEvent.change(await screen.findByLabelText("Knowledge base name"), { target: { value: "Wiki team" } })
  fireEvent.click(screen.getByRole("combobox", { name: /Knowledge source/ }))
  await selectOption("feishu")
  fireEvent.change(screen.getByLabelText("Token"), { target: { value: "offline-token" } })
  fireEvent.change(screen.getByLabelText("Space"), { target: { value: "1234" } })
  fireEvent.click(screen.getByRole("combobox", { name: /Read access/ }))
  await selectOption("Specific users")
  fireEvent.change(screen.getByLabelText("Reader IDs"), { target: { value: "user1, user2" } })
  fireEvent.click(screen.getByRole("combobox", { name: /Management access/ }))
  await selectOption("Specific users")
  fireEvent.change(screen.getByLabelText("Manager IDs"), { target: { value: "other" } })
  fireEvent.click(screen.getByRole("button", { name: "Save" }))
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Managers must also have read access.")
  expect(post).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText("Manager IDs"), { target: { value: "user1" } })
  fireEvent.click(screen.getByRole("button", { name: "Save" }))
  await waitFor(() => expect(post).toHaveBeenCalledWith(root, {
    name: "Wiki team", description: "", kb_type: "feishu",
    additional_params: { feishu_user_token: "offline-token", feishu_space_id: "1234" },
    share_config: {
      version: 2, read_scope: { access_level: "user", user_uids: ["user1", "user2"] },
      manage_scope: { access_level: "user", user_uids: ["user1"] }
    }
  }, auth))
})
