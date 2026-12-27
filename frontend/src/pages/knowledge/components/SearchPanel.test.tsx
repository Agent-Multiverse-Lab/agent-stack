import { afterEach, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { getKnowledgeFileMarkdown, getKnowledgeSettings, listKnowledgeFiles, searchKnowledgeChunks } from "@/api/knowledge"
import { installBrowserStubs } from "@/test/browserStubs"
import { SearchPanel } from "./SearchPanel"

vi.mock("@/api/knowledge", () => ({
  getKnowledgeFileMarkdown: vi.fn(),
  getKnowledgeSettings: vi.fn(),
  listKnowledgeFiles: vi.fn(),
  searchKnowledgeChunks: vi.fn()
}))

afterEach(() => { cleanup(); vi.resetAllMocks() })

it("filters scoped files separately from retrieved chunks and opens the first remaining source without another search", async () => {
  installBrowserStubs()
  vi.mocked(getKnowledgeSettings).mockResolvedValue({
    kb_id: "kb-1", name: "Docs", description: "", status: "active", embedding_model_spec: null,
    settings: { chunker: "title", title_method: "hierarchy", target_level: 3, chunk_token_size: 1024,
      embedding_model_spec: null, top_k: 8, candidate_limit: 20, min_score: null, rerank: false }
  })
  const file = {
    file_id: "a", kb_id: "kb-1", original_file_name: "manual.pdf", original_object_name: "a",
    markdown_object_name: "parsed", content_type: "application/pdf", file_size: 100, status: "indexed" as const, error_message: null
  }
  vi.mocked(listKnowledgeFiles).mockResolvedValue([file, { ...file, file_id: "b", original_file_name: "terms.pdf" }])
  const hit = {
    file_id: "a", file_name: "manual.pdf", chunk_id: "a:0", chunk_index: 0, content: "First hit",
    score: 0.8, rerank_score: null, rerank_rank: null, retrieval_rank: null
  }
  vi.mocked(searchKnowledgeChunks).mockResolvedValue({
    kb_id: "kb-1", embedding_model_spec: "test:embed", embedding_dimension: 3, rerank: null,
    hits: [hit, { ...hit, file_id: "b", file_name: "terms.pdf", chunk_id: "b:0", content: "Second hit" },
      { ...hit, chunk_id: "a:1", chunk_index: 1, content: "Third hit",
        source: { revision: 1, generation: "g1", start_line: 2, end_line: 2 } }]
  })
  vi.mocked(getKnowledgeFileMarkdown).mockResolvedValue({
    file_id: "a", revision: 1, generation: "g1", markdown: "Top\nMatching line"
  })

  render(<SearchPanel kbId="kb-1" />)
  fireEvent.click(await screen.findByRole("button", { name: /Search scope/ }))
  fireEvent.click(screen.getByRole("checkbox", { name: "manual.pdf" }))
  fireEvent.change(screen.getByRole("textbox", { name: "Filter indexed documents" }), { target: { value: "TERMS" } })
  expect(screen.queryByRole("checkbox", { name: "manual.pdf" })).toBeNull()
  fireEvent.click(screen.getByRole("checkbox", { name: "terms.pdf" }))
  fireEvent.change(screen.getByRole("textbox", { name: "Query" }), { target: { value: "hit" } })
  fireEvent.click(screen.getByRole("button", { name: "Search collection" }))
  expect(await screen.findByText(/3 chunks from 2 files/)).toBeTruthy()
  expect(searchKnowledgeChunks).toHaveBeenCalledWith("kb-1", "hit", 8, undefined, { file_ids: ["a", "b"] })
  fireEvent.click(screen.getByRole("button", { name: "Collapse all" }))
  expect(screen.getByRole("button", { name: "Matches in manual.pdf" }).getAttribute("aria-expanded")).toBe("false")
  fireEvent.click(screen.getByRole("button", { name: "Matches in manual.pdf" }))
  expect(screen.getByRole("button", { name: "Matches in terms.pdf" }).getAttribute("aria-expanded")).toBe("false")
  const filter = screen.getByRole("textbox", { name: "Filter results by file or text" })
  fireEvent.change(filter, { target: { value: "ThIrD" } })
  expect(screen.getByText("#03")).toBeTruthy()
  expect(screen.queryByText("First hit")).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Open source for manual.pdf" }))
  expect((await screen.findByText("Matching line")).parentElement?.className).toContain("bg-selection")
  expect(getKnowledgeFileMarkdown).toHaveBeenCalledWith("kb-1", "a")
  fireEvent.change(filter, { target: { value: "unknown" } })
  expect(screen.getByText("No matching chunks")).toBeTruthy()
  expect(screen.queryByRole("complementary")).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }))
  await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(3))
  expect(searchKnowledgeChunks).toHaveBeenCalledTimes(1)
})
