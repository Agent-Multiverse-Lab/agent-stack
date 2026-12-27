import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { apiClient, ApiError } from "@/api/client"
import type { CatalogBase } from "@/api/knowledge-catalog"
import { installBrowserStubs } from "@/test/browserStubs"
import { CatalogSearchDialog } from "./CatalogSearchDialog"

const local: CatalogBase = {
  kb_id: "local/a", name: "Manual", description: "", created_by: "owner",
  kb_type: "milvus", supports_documents: true, supports_document_read: true, can_manage: false
}
const wiki: CatalogBase = {
  ...local, kb_id: "wiki", name: "Wiki", kb_type: "feishu", supports_documents: false
}
const auth = expect.objectContaining({ requiresAuth: true, signal: expect.anything() })

beforeEach(() => { installBrowserStubs() })
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

async function submit() {
  fireEvent.change(await screen.findByRole("textbox", { name: "Search selected collections" }), { target: { value: "  team docs  " } })
  fireEvent.click(screen.getByRole("button", { name: "Search" }))
}

it("keeps readable file hits when another collection denies access and excludes external file lists", async () => {
  const get = vi.spyOn(apiClient, "apiGet")
    .mockRejectedValueOnce(new ApiError("Access revoked", 403))
    .mockResolvedValueOnce({
      files: [{ file_id: "report/1", filename: "report.md", revision: 4, generation: "v1", status: "indexed" }],
      has_more: false
    })
    .mockResolvedValueOnce({ content: "4  Report text", next_offset: null })
  const post = vi.spyOn(apiClient, "apiPost")
  render(<CatalogSearchDialog bases={[{ ...local, kb_id: "revoked", name: "Revoked" }, local, wiki]} onClose={vi.fn()} />)
  await submit()
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Access revoked")
  expect(await screen.findByText("report.md")).toBeTruthy()
  expect(get).toHaveBeenCalledTimes(2)
  expect(get).toHaveBeenNthCalledWith(1, "/api/knowledge/knowledge-bases/revoked/documents/search?query=team+docs&offset=0&limit=25", auth)
  expect(get).toHaveBeenNthCalledWith(2, "/api/knowledge/knowledge-bases/local%2Fa/documents/search?query=team+docs&offset=0&limit=25", auth)
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole("button", { name: "Open source" }))
  expect(await screen.findByText(/Report text/)).toBeTruthy()
  expect(get).toHaveBeenLastCalledWith("/api/knowledge/knowledge-bases/local%2Fa/documents/report%2F1/open?offset=0&revision=4&generation=v1", auth)
})

it("queries Feishu only when selected and opens its node through the same library", async () => {
  const post = vi.spyOn(apiClient, "apiPost").mockResolvedValue({
    result: [{ content: "Team handbook", metadata: { file_id: "node7", source: "Team handbook", result_type: "document" } }]
  })
  const get = vi.spyOn(apiClient, "apiGet").mockResolvedValue({ content: "1  Wiki text", next_offset: null })
  render(<CatalogSearchDialog bases={[local, wiki]} onClose={vi.fn()} />)
  fireEvent.click(await screen.findByRole("button", { name: "Content" }))
  fireEvent.click(screen.getByRole("checkbox", { name: /Manual/ }))
  fireEvent.click(screen.getByRole("checkbox", { name: /Wiki/ }))
  await submit()
  expect(await screen.findByText("Team handbook")).toBeTruthy()
  expect(post).toHaveBeenCalledTimes(1)
  expect(post).toHaveBeenCalledWith("/api/knowledge/knowledge-bases/wiki/query", { query: "team docs", meta: {} }, auth)
  fireEvent.click(screen.getByRole("button", { name: "Open source" }))
  expect(await screen.findByText(/Wiki text/)).toBeTruthy()
  expect(get).toHaveBeenCalledWith("/api/knowledge/knowledge-bases/wiki/documents/node7/open?offset=0", auth)
})
