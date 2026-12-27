import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter, Route, Routes } from "react-router"

import {
  getKnowledgeBase,
  getKnowledgeFileMarkdown,
  saveKnowledgeMarkdown,
  saveKnowledgeSettings,
  deleteKnowledgeBase,
  getKnowledgeGraph,
  listKnowledgeFiles,
  listKnowledgeFolders,
  listKnowledgeTasks,
  getKnowledgeSettings,
  startKnowledgeTask,
  uploadKnowledgeFile,
  deleteKnowledgeFile,
  chatWithKnowledgeBase,
  searchKnowledgeEntities,
  getKnowledgeFileChunks,
  searchKnowledgeChunks,
} from "@/api/knowledge"
import { ApiError } from "@/api/client"
import { getEvaluationAccess, listEvaluationDatasets, listEvaluationRuns } from "@/api/knowledge-evaluation"
import KnowledgeBaseDetailPage from "@/pages/knowledge/KnowledgeBaseDetailPage"
import { installBrowserStubs } from "@/test/browserStubs"

vi.mock("@/api/knowledge-evaluation", () => ({
  getEvaluationAccess: vi.fn(),
  listEvaluationDatasets: vi.fn(),
  listEvaluationRuns: vi.fn()
}))

vi.mock("@/api/knowledge", () => ({
  getKnowledgeBase: vi.fn(),
  deleteKnowledgeBase: vi.fn(),
  listKnowledgeFiles: vi.fn(),
  getKnowledgeFileMarkdown: vi.fn(),
  saveKnowledgeMarkdown: vi.fn(),
  reparseKnowledgeFile: vi.fn(),
  getOriginalFile: vi.fn(),
  processPendingFiles: vi.fn(),
  retryKnowledgeParse: vi.fn(),
  cancelKnowledgeTask: vi.fn(),
  listKnowledgeFolders: vi.fn(),
  saveKnowledgeFolder: vi.fn(),
  deleteKnowledgeFolder: vi.fn(),
  updateKnowledgeFile: vi.fn(),
  downloadKnowledgeFile: vi.fn(),
  saveKnowledgeDownload: vi.fn(),
  listKnowledgeTasks: vi.fn(),
  getKnowledgeSettings: vi.fn(),
  saveKnowledgeSettings: vi.fn(),
  startKnowledgeTask: vi.fn(),
  startKnowledgeEvaluation: vi.fn(),
  deleteKnowledgeFile: vi.fn(),
  uploadKnowledgeFile: vi.fn(),
  getKnowledgeGraph: vi.fn(),
  searchKnowledgeEntities: vi.fn(),
  chatWithKnowledgeBase: vi.fn(),
  getKnowledgeFileChunks: vi.fn(),
  searchKnowledgeChunks: vi.fn()
}))

function renderPage(url = "/knowledge/kb-1") {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path="/knowledge" element={<div>Knowledge List</div>} />
        <Route path="/knowledge/:kbId" element={<KnowledgeBaseDetailPage />} />
      </Routes>
    </MemoryRouter>
  )
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(getEvaluationAccess).mockRejectedValue(new ApiError("Admin required", 403))
  installBrowserStubs()
  HTMLElement.prototype.scrollTo = vi.fn()
  vi.mocked(listKnowledgeFolders).mockResolvedValue([])
  vi.mocked(listKnowledgeTasks).mockResolvedValue([])
  vi.mocked(startKnowledgeTask).mockImplementation(async (kbId, operation, fileIds) => ({
    task_id: "task-1", kb_id: kbId, operation, status: "pending", total: fileIds.length,
    completed: 0, results: [], report: null, error: null, created_at: "2026-01-01T00:00:00Z", finished_at: null
  }))
  vi.mocked(getKnowledgeSettings).mockResolvedValue({
    kb_id: "kb-1", name: "Docs", description: "", status: "active", embedding_model_spec: null,
    settings: { chunker: "title", title_method: "hierarchy", target_level: 3, chunk_token_size: 1024,
      embedding_model_spec: null, top_k: 8, candidate_limit: 20, min_score: null, rerank: false }
  })
  vi.mocked(getKnowledgeBase).mockResolvedValue({
    kb_id: "kb-1",
    name: "Docs",
    description: "",
    status: "active"
  })
  vi.mocked(getKnowledgeFileMarkdown).mockResolvedValue({
    revision: 1,
    file_id: "file-1",
    markdown: "# Doc"
  })
  vi.mocked(getKnowledgeFileChunks).mockResolvedValue({
    file_id: "file-1",
    chunks: [],
    has_more: false
  })
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    {
      file_id: "file-1",
      kb_id: "kb-1",
      original_file_name: "manual.pdf",
      original_object_name: "knowledge-files/u/kb-1/file-1/original/manual.pdf",
      markdown_object_name: "knowledge-files/u/kb-1/file-1/parsed/document.md",
      content_type: "application/pdf",
      file_size: 100,
      status: "uploaded",
      error_message: null
    }
  ])
  vi.mocked(getKnowledgeGraph).mockResolvedValue({
    kb_id: "kb-1",
    nodes: [
      {
        entity_id: "e1",
        name: "OpenAI",
        type: "组织",
        description: "",
        file_id: "file-1"
      },
      {
        entity_id: "e2",
        name: "GPT",
        type: "产品",
        description: "",
        file_id: "file-1"
      }
    ],
    edges: [
      {
        relation_id: "r1",
        file_id: "file-1",
        source_entity_id: "e1",
        target_entity_id: "e2",
        type: "发布"
      }
    ],
    entity_count: 2,
    relation_count: 1
  })
})

afterEach(cleanup)

it("renders detail page with file list", async () => {
  renderPage()

  expect(await screen.findByRole("heading", { name: "Docs", level: 1 })).toBeTruthy()
  expect(screen.getByRole("tab", { name: "Documents" })).toBeTruthy()
  expect(screen.getByRole("tab", { name: "Knowledge Graph" })).toBeTruthy()
  expect((await screen.findAllByText("manual.pdf"))[0]).toBeTruthy()
})

it("parse action posts and refreshes the file list", async () => {
  const { container } = renderPage()
  await screen.findAllByText("manual.pdf")
  const readsBeforeSubmission = vi.mocked(listKnowledgeFiles).mock.calls.length

  fireEvent.click(screen.getByRole("button", { name: "Open file actions" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Parse file" }))

  await waitFor(() =>
    expect(startKnowledgeTask).toHaveBeenCalledWith("kb-1", "parse", ["file-1"])
  )
  await waitFor(() => expect(vi.mocked(listKnowledgeFiles).mock.calls.length).toBeGreaterThan(readsBeforeSubmission))
  expect(container.querySelector("input[type='file']")).not.toBeNull()
})

it("graph tab renders one circle per node", async () => {
  const { container } = renderPage();
  await screen.findAllByText("manual.pdf");

  fireEvent.click(screen.getByRole("tab", { name: "Knowledge Graph" }));

  await waitFor(() =>
    expect(container.querySelectorAll("svg g circle").length).toBe(2)
  );
});


it("filters documents without losing the selected preview", async () => {
  renderPage()
  const docButtons = await screen.findAllByRole("button", { name: /manual.pdf/ })
  fireEvent.click(docButtons[0]!)
  fireEvent.change(screen.getByRole("textbox", { name: "Search files" }), { target: { value: "missing" } })
  expect(screen.getByText("No matching documents")).toBeTruthy()
  expect(within(screen.getByRole("region", { name: "Document preview" })).getByText("manual.pdf")).toBeTruthy()
})

it("retries a failed file list", async () => {
  vi.mocked(listKnowledgeFiles).mockRejectedValueOnce(new Error("Files unavailable"))
  renderPage()
  expect(await screen.findByText("Files unavailable")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  expect((await screen.findAllByText("manual.pdf"))[0]).toBeTruthy()
})

it("uploads supported files and skips unsupported files", async () => {
  renderPage()
  await screen.findAllByText("manual.pdf")
  const pdf = new File(["document"], "guide.pdf", { type: "application/pdf" })
  Object.defineProperty(pdf, "webkitRelativePath", { value: "" })
  const xls = new File(["legacy"], "old.xls")
  const json = new File(['{"ok":true}'], "notes.json", { type: "application/json" })
  const zip = new File(["zip"], "bundle.zip", { type: "application/zip" })
  const unsupported = new File(["binary"], "program.exe")
  const legacyPpt = new File(["legacy"], "old.ppt")
  fireEvent.change(screen.getByLabelText("Choose files to upload"), {
    target: { files: [pdf, unsupported, xls, legacyPpt, json, zip] }
  })
  await waitFor(() => expect(uploadKnowledgeFile).toHaveBeenCalledTimes(4))
  expect(uploadKnowledgeFile).toHaveBeenNthCalledWith(1, "kb-1", pdf, null)
  expect(uploadKnowledgeFile).toHaveBeenNthCalledWith(2, "kb-1", xls, null)
  expect(uploadKnowledgeFile).toHaveBeenNthCalledWith(3, "kb-1", json, null)
  expect(uploadKnowledgeFile).toHaveBeenNthCalledWith(4, "kb-1", zip, null)
})

it("keeps documents readable when the bound embedding model is unavailable", async () => {
  const config = await getKnowledgeSettings("kb-1")
  vi.mocked(getKnowledgeSettings).mockResolvedValue({ ...config, embedding_available: false })
  const [file] = await listKnowledgeFiles("kb-1")
  vi.mocked(listKnowledgeFiles).mockResolvedValue([{ ...file!, status: "parsed" }])
  renderPage()
  expect(await screen.findByText(/bound embedding model is disabled or unavailable/i)).toBeTruthy()
  fireEvent.click((await screen.findAllByRole("button", { name: /manual.pdf/ }))[0]!)
  expect(await screen.findByText("# Doc")).toBeTruthy()
  expect(screen.getByRole("button", { name: "Build index" })).toHaveProperty("disabled", true)
  expect(screen.getByRole("button", { name: "Index pending" })).toHaveProperty("disabled", true)
})

it("respects the parse, index and graph extraction status contract", async () => {
  const uploaded = (await vi.mocked(listKnowledgeFiles)("kb-1"))[0]!
  vi.mocked(listKnowledgeFiles).mockResolvedValue([{ ...uploaded, status: "parsed" }])
  renderPage()
  const [doc] = await screen.findAllByRole("button", { name: /manual.pdf/ })
  fireEvent.click(doc!)
  fireEvent.click(screen.getByRole("button", { name: "Open file actions" }))
  expect((await screen.findByRole("menuitem", { name: "Parse file" })).getAttribute("aria-disabled")).toBe("true")
  expect(screen.getByRole("menuitem", { name: "Extract graph" }).getAttribute("aria-disabled")).toBe("true")
  vi.mocked(listKnowledgeFiles).mockResolvedValue([{ ...uploaded, status: "indexed" }])
  fireEvent.click(screen.getByRole("menuitem", { name: "Build index" }))
  await waitFor(() => expect(startKnowledgeTask).toHaveBeenCalledWith("kb-1", "index", ["file-1"]))
  fireEvent.click(await screen.findByRole("button", { name: "Extract graph" }))
  await waitFor(() => expect(startKnowledgeTask).toHaveBeenCalledWith("kb-1", "extract", ["file-1"]))
})

it("guards parse and delete while a file operation is running", async () => {
  let finishParse: (value: Awaited<ReturnType<typeof startKnowledgeTask>>) => void = () => {}
  vi.mocked(startKnowledgeTask).mockImplementation(() => new Promise((resolve) => { finishParse = resolve }))
  renderPage()
  const [doc2] = await screen.findAllByRole("button", { name: /manual.pdf/ })
  fireEvent.click(doc2!)
  fireEvent.click(screen.getByRole("button", { name: "Parse file" }))
  fireEvent.click(screen.getByRole("button", { name: "Parse file" }))
  expect(startKnowledgeTask).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole("button", { name: "Open file actions" }))
  expect((await screen.findByRole("menuitem", { name: "Delete file" })).getAttribute("aria-disabled")).toBe("true")
  expect(deleteKnowledgeFile).not.toHaveBeenCalled()
  await act(async () => finishParse({
    task_id: "task-1", kb_id: "kb-1", operation: "parse", status: "pending", total: 1,
    completed: 0, results: [], report: null, error: null, created_at: "2026-01-01T00:00:00Z", finished_at: null
  }))
  await waitFor(() => expect(screen.queryAllByText("Parsing…")).toHaveLength(0))
})

it("opens graph entities using the keyboard and reports search failure", async () => {
  vi.mocked(searchKnowledgeEntities).mockRejectedValue(new Error("Search unavailable"))
  renderPage()
  await screen.findAllByText("manual.pdf")
  fireEvent.click(screen.getByRole("tab", { name: "Knowledge Graph" }))
  const entity = await screen.findByRole("button", { name: "OpenAI" })
  fireEvent.keyDown(entity, { key: "Enter" })
  expect(screen.getByRole("heading", { name: "OpenAI" })).toBeTruthy()
  expect(screen.getByRole("button", { name: "Relation source" })).toBeTruthy()
  expect(screen.getByRole("button", { name: "2-hop" }).getAttribute("aria-pressed")).toBe("true")
  fireEvent.click(screen.getByRole("button", { name: "1-hop" }))
  expect(screen.getByRole("button", { name: "1-hop" }).getAttribute("aria-pressed")).toBe("true")
  fireEvent.change(screen.getByRole("textbox", { name: "Search entities" }), { target: { value: "OpenAI" } })
  fireEvent.click(screen.getByRole("button", { name: "Search" }))
  const searchAlert = await screen.findByRole("alert")
  expect(searchAlert.textContent).toContain("Search unavailable")
  expect(searchAlert.className).toContain("text-destructive")
})

it("sends knowledge questions with citations and retries failed requests", async () => {
  vi.mocked(chatWithKnowledgeBase).mockRejectedValueOnce(new Error("Answer unavailable")).mockResolvedValue({ kb_id: "kb-1", answer: "Answer from the document [1]", citations: [{ file_id: "file-1", file_name: "manual.pdf", chunk_id: "chunk-1", excerpt: "Supporting passage" }] })
  renderPage()
  await screen.findAllByText("manual.pdf")
  fireEvent.click(screen.getByRole("tab", { name: "Knowledge Chat" }))
  fireEvent.click(await screen.findByRole("button", { name: "Summarize the main topics" }))
  expect(chatWithKnowledgeBase).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole("button", { name: "Send question" }))
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Answer unavailableRetry")
  fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  expect(await screen.findByText("Supporting passage")).toBeTruthy()
  expect(chatWithKnowledgeBase).toHaveBeenNthCalledWith(2, "kb-1", "Summarize the main topics")
  expect(screen.getAllByText("Summarize the main topics")).toHaveLength(1)
  fireEvent.click(screen.getByRole("button", { name: "Clear conversation" }))
  expect(screen.queryByText("Supporting passage")).toBeNull()
  expect(screen.getByRole("heading", { name: "Ask your collection" })).toBeTruthy()
})


it.each(["resolve", "reject"])("ignores a cleared graph search that later %ss without interrupting a new search", async (outcome) => {
  type SearchResponse = Awaited<ReturnType<typeof searchKnowledgeEntities>>
  let resolveFirst: (value: SearchResponse) => void = () => {}
  let rejectFirst: (error: Error) => void = () => {}
  let resolveSecond: (value: SearchResponse) => void = () => {}
  const first = new Promise<SearchResponse>((resolve, reject) => { resolveFirst = resolve; rejectFirst = reject })
  const second = new Promise<SearchResponse>((resolve) => { resolveSecond = resolve })
  vi.mocked(searchKnowledgeEntities).mockReturnValueOnce(first).mockReturnValueOnce(second)
  const { container } = renderPage()
  await screen.findAllByText("manual.pdf")
  fireEvent.click(screen.getByRole("tab", { name: "Knowledge Graph" }))
  const input = await screen.findByRole("textbox", { name: "Search entities" })
  fireEvent.change(input, { target: { value: "Old query" } })
  fireEvent.click(screen.getByRole("button", { name: "Search" }))
  fireEvent.click(screen.getByRole("button", { name: "Clear" }))
  expect(input).toHaveProperty("value", "")
  fireEvent.change(input, { target: { value: "New query" } })
  fireEvent.click(screen.getByRole("button", { name: "Search" }))
  expect(searchKnowledgeEntities).toHaveBeenCalledTimes(2)
  await act(async () => {
    if (outcome === "resolve") resolveFirst({ kb_id: "kb-1", hits: [{ entity_id: "e1", name: "OpenAI", type: "organization", description: "", file_id: "file-1", similarity: 1 }] })
    else rejectFirst(new Error("Stale search failure"))
  })
  expect(screen.queryByText("1 matching entities")).toBeNull()
  expect(screen.queryByText("Stale search failure")).toBeNull()
  expect(container.querySelectorAll("svg g circle")).toHaveLength(2)
  expect(screen.getByRole("button", { name: "Search" })).toHaveProperty("disabled", true)
  await act(async () => { resolveSecond({ kb_id: "kb-1", hits: [] }) })
  expect(screen.getByText("0 matching entities")).toBeTruthy()
  expect(screen.getByRole("button", { name: "Search" })).toHaveProperty("disabled", false)
})

it("keeps the collection identity and back link in navigation", async () => {
  renderPage()
  expect(await screen.findByRole("heading", { name: "Docs" })).toBeTruthy()
  const navigation = screen.getByRole("navigation", { name: "Knowledge base navigation" })
  expect(within(navigation).getByText("Docs")).toBeTruthy()
  expect(within(navigation).getByRole("link", { name: "Knowledge Bases" }).getAttribute("href")).toBe("/knowledge")
  expect(screen.getAllByText("Docs")).toHaveLength(1)
  expect(await screen.findByRole("tab", { name: "Documents" })).toBeTruthy()
  expect(screen.getByRole("tab", { name: "Chunks" })).toBeTruthy()
  expect(screen.getByRole("tab", { name: "Search" })).toBeTruthy()
})

it("shows real collection statistics in the documents panel", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    {
      file_id: "file-1",
      kb_id: "kb-1",
      original_file_name: "manual.pdf",
      original_object_name: "original",
      markdown_object_name: null,
      content_type: "application/pdf",
      file_size: 2048,
      status: "indexed",
      error_message: null
    },
    {
      file_id: "file-2",
      kb_id: "kb-1",
      original_file_name: "notes.txt",
      original_object_name: "original-2",
      markdown_object_name: null,
      content_type: "text/plain",
      file_size: 1024,
      status: "uploaded",
      error_message: null
    }
  ])
  renderPage()
  expect(await screen.findByText("2")).toBeTruthy()
  expect(screen.getByText("1 indexed")).toBeTruthy()
  expect(screen.getByText(/3.0 KB/)).toBeTruthy()
})

it("shows file size, updated time, status filtering and a chunks action", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    {
      file_id: "file-1",
      kb_id: "kb-1",
      original_file_name: "manual.pdf",
      original_object_name: "original",
      markdown_object_name: "parsed/document.md",
      content_type: "application/pdf",
      file_size: 2048,
      status: "indexed",
      error_message: null,
      updated_at: "2026-01-02T10:30:00Z"
    },
    {
      file_id: "file-2",
      kb_id: "kb-1",
      original_file_name: "draft.txt",
      original_object_name: "original-2",
      markdown_object_name: null,
      content_type: "text/plain",
      file_size: 512,
      status: "uploaded",
      error_message: "Parser timed out",
      updated_at: "2026-01-03T09:00:00Z"
    }
  ])
  renderPage()
  await screen.findByRole("button", { name: /manual.pdf/ })
  expect(screen.getAllByText("2.0 KB").length).toBeGreaterThan(0)
  expect(screen.getAllByText("512 B").length).toBeGreaterThan(0)
  expect(screen.getAllByText(/2026/).length).toBeGreaterThan(0)

  fireEvent.click(screen.getByRole("button", { name: "Filter by status" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Uploaded" }))
  expect(screen.queryByRole("button", { name: /manual.pdf/ })).toBeNull()
  expect(screen.getByRole("button", { name: /draft.txt/ })).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Filter by status" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Indexed" }))
  expect(screen.queryByRole("button", { name: /draft.txt/ })).toBeNull()

  fireEvent.click(screen.getByRole("button", { name: "Filter by status" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "All statuses" }))
  fireEvent.click(screen.getAllByRole("button", { name: "Open file actions" })[0]!)
  fireEvent.click(await screen.findByRole("menuitem", { name: "View chunks" }))
  await waitFor(() => expect(getKnowledgeFileChunks).toHaveBeenCalledWith("kb-1", "file-1", 20, 0))
})

it("browses indexed chunks for a document", async () => {
  vi.mocked(getKnowledgeFileChunks).mockResolvedValue({
    file_id: "file-1",
    chunks: [
      {
        chunk_id: "file-1:0",
        chunk_index: 0,
        content: "The refund policy allows returns within 30 days.",
        metadata: { file_name: "manual.pdf" }
      },
      {
        chunk_id: "file-1:1",
        chunk_index: 1,
        content: "Shipping usually takes three business days.",
        metadata: {}
      }
    ],
    has_more: false
  })
  renderPage()
  await screen.findAllByText("manual.pdf")
  fireEvent.click(screen.getByRole("tab", { name: "Chunks" }))
  expect(await screen.findByText(/refund policy/, { selector: "pre" })).toBeTruthy()
  expect(screen.getByText("Chunk 1")).toBeTruthy()
  expect(screen.getByText("Chunk 2")).toBeTruthy()
})

it("searches chunks with a configurable top K and groups results by document", async () => {
  vi.mocked(searchKnowledgeChunks).mockResolvedValue({
    kb_id: "kb-1",
    hits: [
      {
        chunk_id: "file-1:0",
        chunk_index: 0,
        file_id: "file-1",
        file_name: "manual.pdf",
        content: "The refund policy allows returns within 30 days.",
        score: 0.9123,
        rerank_score: null,
        retrieval_rank: null,
        rerank_rank: null
      },
      {
        chunk_id: "file-1:1",
        chunk_index: 1,
        file_id: "file-1",
        file_name: "manual.pdf",
        content: "Shipping usually takes three business days.",
        score: 0.75,
        rerank_score: null,
        retrieval_rank: null,
        rerank_rank: null
      }
    ],
    rerank: null,
    embedding_model_spec: "text-embedding-3-small",
    embedding_dimension: 1536
  })
  renderPage()
  await screen.findAllByText("manual.pdf")
  fireEvent.click(screen.getByRole("tab", { name: "Search" }))
  await waitFor(() => expect(getKnowledgeSettings).toHaveBeenCalledWith("kb-1"))
  await waitFor(() => expect(screen.getByRole("spinbutton", { name: "Top K" })).toHaveProperty("value", "8"))
  fireEvent.change(screen.getByRole("textbox", { name: "Query" }), { target: { value: "refund" } })
  fireEvent.change(screen.getByRole("spinbutton", { name: "Top K" }), { target: { value: "5" } })
  fireEvent.click(screen.getByRole("button", { name: "Search collection" }))
  await waitFor(() => expect(searchKnowledgeChunks).toHaveBeenCalledWith("kb-1", "refund", 5, undefined))
  expect(await screen.findByText(/refund policy/)).toBeTruthy()
  expect(screen.getByText(/2 chunks from 1 files/)).toBeTruthy()
  expect(screen.getByText("0.9123")).toBeTruthy()
  expect(screen.getByText(/text-embedding-3-small/)).toBeTruthy()
})

it("keeps the draft and original revision on a Markdown conflict", async () => {
  const [file] = await vi.mocked(listKnowledgeFiles)("kb-1")
  vi.mocked(listKnowledgeFiles).mockResolvedValue([{ ...file!, status: "parsed" }])
  vi.mocked(saveKnowledgeMarkdown).mockRejectedValue(new Error("正文修订冲突"))
  renderPage()
  fireEvent.click(await screen.findByRole("button", { name: /manual.pdf/ }))
  fireEvent.click(await screen.findByRole("button", { name: "Edit text" }))
  const editor = screen.getByRole("textbox", { name: "Edit Markdown" })
  fireEvent.change(editor, { target: { value: "我的修改" } })
  fireEvent.click(screen.getByRole("button", { name: "Save text" }))
  expect(await screen.findByText("正文修订冲突")).toBeTruthy()
  expect(editor).toHaveProperty("value", "我的修改")
  expect(saveKnowledgeMarkdown).toHaveBeenCalledWith("kb-1", "file-1", 1, "我的修改")
})

it("uses temporary hybrid options, renders safe text and returns to the same search", async () => {
  const [file] = await vi.mocked(listKnowledgeFiles)("kb-1")
  vi.mocked(listKnowledgeFiles).mockResolvedValue([{ ...file!, status: "indexed" }])
  const source = { revision: 2, generation: "G5", start_line: 3, end_line: 3 }
  vi.mocked(searchKnowledgeChunks).mockResolvedValue({
    kb_id: "kb-1", embedding_model_spec: "test:embed", embedding_dimension: 3, rerank: null,
    hits: [{
      file_id: "file-1", file_name: "manual.pdf", chunk_id: "file-1:0", chunk_index: 0, source,
      content: "<img>保修期", score_type: "hybrid", score: 0, rerank_score: null, rerank_rank: null, retrieval_rank: null,
      highlights: [{ text: "<img>", matched: false }, { text: "保修期", matched: true }]
    }]
  })
  vi.mocked(getKnowledgeFileMarkdown).mockResolvedValue({
    file_id: "file-1", file_name: "renamed.pdf", revision: 2, generation: "G5", markdown: "前言\n\n实际条款"
  })
  renderPage()
  await screen.findByText("manual.pdf")
  fireEvent.click(screen.getByRole("tab", { name: "Search" }))
  fireEvent.click(await screen.findByRole("button", { name: "Hybrid" }))
  fireEvent.click(await screen.findByRole("button", { name: /Search scope/ }))
  fireEvent.click(await screen.findByRole("checkbox", { name: "manual.pdf" }))
  fireEvent.change(screen.getByRole("textbox", { name: "Query" }), { target: { value: "保修期" } })
  fireEvent.click(screen.getByRole("button", { name: "Search collection" }))
  expect(await screen.findByText("0.0000")).toBeTruthy()
  expect(searchKnowledgeChunks).toHaveBeenCalledWith("kb-1", "保修期", 8, undefined, { search_mode: "hybrid", file_ids: ["file-1"] })
  expect(screen.getByText("保修期", { selector: "mark" })).toBeTruthy()
  expect(document.querySelector("article img")).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: /View document/ }))
  expect(await screen.findByText("renamed.pdf")).toBeTruthy()
  expect(screen.getByText("实际条款").parentElement?.className).toContain("bg-selection")
  const preview = screen.getByRole("complementary", { name: "Matched document" })
  expect(within(preview).getByText("实际条款")).toBeTruthy()
  fireEvent.click(within(preview).getByRole("button", { name: "Close preview" }))
  expect(screen.queryByText("实际条款")).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Raw JSON" }))
  const results = screen.getByRole("region", { name: "Search results" })
  expect(JSON.parse(results.textContent ?? "")).toMatchObject({
    hits: [{ chunk_id: "file-1:0", content: "<img>保修期", source }]
  })
  expect(results.querySelector("img")).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Raw JSON" }))
  expect(within(results).getByText("保修期", { selector: "mark" })).toBeTruthy()
  expect(screen.getByRole("textbox", { name: "Query" })).toHaveProperty("value", "保修期")
  expect(searchKnowledgeChunks).toHaveBeenCalledTimes(1)
})

it("does not show a different generation at the same chunk number", async () => {
  vi.mocked(getKnowledgeFileChunks).mockResolvedValue({
    file_id: "file-1", has_more: false,
    chunks: [{ chunk_id: "file-1:0", chunk_index: 0, content: "原引用", metadata: {},
      source: { revision: 1, generation: "G1", start_line: 1, end_line: 1 } }]
  })
  vi.mocked(getKnowledgeFileMarkdown).mockResolvedValue({
    file_id: "file-1", revision: 1, generation: "G2", markdown: "不可错配"
  })
  renderPage()
  fireEvent.click(await screen.findByRole("tab", { name: "Chunks" }))
  fireEvent.click(await screen.findByRole("button", { name: /View document/ }))
  expect(await screen.findByText(/reference is no longer valid/i)).toBeTruthy()
  expect(screen.queryByText("不可错配")).toBeNull()
})

it("validates settings dialog inputs and deletes a knowledge base with confirmation", async () => {
  let finishDelete: (value: { kb_id: string; deleted_file_count: number }) => void = () => {}
  vi.mocked(deleteKnowledgeBase).mockImplementation(
    () => new Promise((resolve) => { finishDelete = resolve })
  )
  renderPage()
  await screen.findByRole("heading", { name: "Docs", level: 1 })

  fireEvent.click(screen.getByRole("button", { name: "Configure knowledge base" }))
  const settingsDialog = await screen.findByRole("dialog")
  expect(await within(settingsDialog).findByText("By heading")).toBeTruthy()
  expect(within(settingsDialog).getByText("By hierarchy")).toBeTruthy()
  expect(within(settingsDialog).getByLabelText("Top K").getAttribute("max")).toBe("100")
  expect(within(settingsDialog).getByLabelText("Candidate limit").getAttribute("max")).toBe("200")

  const saveButton = within(settingsDialog).getByRole("button", { name: "Save settings" })
  const nameInput = within(settingsDialog).getByLabelText("Name")
  fireEvent.change(nameInput, { target: { value: "bad/name" } })
  expect(within(settingsDialog).getByText(/Name cannot contain/)).toBeTruthy()
  expect(saveButton).toHaveProperty("disabled", true)
  fireEvent.change(nameInput, { target: { value: "Docs" } })
  expect(saveButton).toHaveProperty("disabled", false)

  fireEvent.click(within(settingsDialog).getByRole("button", { name: "Hybrid" }))
  fireEvent.change(within(settingsDialog).getByLabelText("Vector weight"), { target: { value: "0" } })
  fireEvent.change(within(settingsDialog).getByLabelText("BM25 weight"), { target: { value: "0" } })
  expect(within(settingsDialog).getByText("At least one weight must be greater than zero.")).toBeTruthy()
  expect(saveButton).toHaveProperty("disabled", true)

  fireEvent.click(within(settingsDialog).getByRole("button", { name: "Delete knowledge base" }))
  expect(await screen.findByText("Delete this knowledge base?")).toBeTruthy()
  const dialogs = screen.getAllByRole("dialog")
  const confirmDialog = dialogs[dialogs.length - 1]!
  expect(within(confirmDialog).getByText("This will permanently delete Docs and all of its files.")).toBeTruthy()

  const confirmDeleteBtn = within(confirmDialog).getByRole("button", { name: "Delete knowledge base" })
  const cancelDeleteBtn = within(confirmDialog).getByRole("button", { name: "Cancel" })
  fireEvent.click(confirmDeleteBtn)
  expect(deleteKnowledgeBase).toHaveBeenCalledWith("kb-1")
  expect(confirmDeleteBtn).toHaveProperty("disabled", true)
  expect(cancelDeleteBtn).toHaveProperty("disabled", true)

  await act(async () => finishDelete({ kb_id: "kb-1", deleted_file_count: 1 }))
  expect(await screen.findByText("Knowledge List")).toBeTruthy()
})

it("allows editing and reparsing extracted files with index and graph invalidation notice", async () => {
  const [file] = await vi.mocked(listKnowledgeFiles)("kb-1")
  vi.mocked(listKnowledgeFiles).mockResolvedValue([{ ...file!, status: "extracted" }])
  vi.mocked(saveKnowledgeMarkdown).mockResolvedValue({
    file_id: "file-1",
    revision: 2,
    markdown: "# Updated Doc"
  })
  renderPage()
  fireEvent.click(await screen.findByRole("button", { name: /manual.pdf/ }))
  fireEvent.click(await screen.findByRole("button", { name: "Edit text" }))
  expect(screen.getByText(/invalidates existing indexes and knowledge graph/i)).toBeTruthy()
  const editor = screen.getByRole("textbox", { name: "Edit Markdown" })
  fireEvent.change(editor, { target: { value: "# Updated Doc" } })
  fireEvent.click(screen.getByRole("button", { name: "Save text" }))
  await waitFor(() =>
    expect(saveKnowledgeMarkdown).toHaveBeenCalledWith("kb-1", "file-1", 1, "# Updated Doc")
  )
  fireEvent.click(await screen.findByRole("button", { name: "Reparse from original" }))
  expect(screen.getByText(/indexes and knowledge graph will be invalidated/i)).toBeTruthy()
})

it("loads only the selected evaluation workspace and keeps the personal draft across switches", async () => {
  vi.mocked(getEvaluationAccess).mockResolvedValue({ kb_id: "kb-1", name: "Docs", permission: "manage", supports_documents: true })
  vi.mocked(listEvaluationDatasets).mockResolvedValue([])
  vi.mocked(listEvaluationRuns).mockResolvedValue([])
  renderPage()
  await screen.findAllByText("manual.pdf")
  vi.mocked(listKnowledgeTasks).mockClear()
  fireEvent.click(screen.getByRole("tab", { name: "Evaluation" }))
  expect(await screen.findByRole("button", { name: "Upload benchmark" })).toBeTruthy()
  expect(listKnowledgeTasks).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole("tab", { name: "Retrieval evaluation" }))
  const draft = await screen.findByRole("textbox", { name: "Paste evaluation dataset JSON" })
  fireEvent.change(draft, { target: { value: "draft" } })
  fireEvent.click(screen.getByRole("tab", { name: "Benchmarks and runs" }))
  fireEvent.click(screen.getByRole("tab", { name: "Retrieval evaluation" }))
  expect(screen.getByRole("textbox", { name: "Paste evaluation dataset JSON" })).toHaveProperty("value", "draft")
})

it("opens a shared evaluation link without loading personal files or exposing read-only actions", async () => {
  vi.mocked(getEvaluationAccess).mockResolvedValue({ kb_id: "kb-1", name: "Shared", permission: "read", supports_documents: true })
  vi.mocked(listEvaluationDatasets).mockResolvedValue([])
  vi.mocked(listEvaluationRuns).mockResolvedValue([])
  renderPage("/knowledge/kb-1?tab=evaluation")
  expect(await screen.findByText("No benchmarks yet")).toBeTruthy()
  expect(getEvaluationAccess).toHaveBeenCalledWith("kb-1")
  expect(getKnowledgeBase).not.toHaveBeenCalled()
  expect(listKnowledgeFiles).not.toHaveBeenCalled()
  expect(screen.queryByRole("button", { name: "Upload benchmark" })).toBeNull()
  expect(screen.queryByRole("button", { name: "New evaluation" })).toBeNull()
})

it("keeps chat, search, and evaluation tab state mounted and syncs settings silently on save", async () => {
  vi.mocked(chatWithKnowledgeBase).mockResolvedValue({
    kb_id: "kb-1",
    answer: "Preserved chat answer",
    citations: []
  })
  vi.mocked(searchKnowledgeChunks).mockResolvedValue({
    kb_id: "kb-1",
    hits: [
      {
        chunk_id: "file-1:0",
        chunk_index: 0,
        file_id: "file-1",
        file_name: "manual.pdf",
        content: "Preserved search hit",
        score: 0.9,
        rerank_score: null,
        retrieval_rank: null,
        rerank_rank: null
      }
    ],
    rerank: null,
    embedding_model_spec: "text-embedding-3-small",
    embedding_dimension: 1536
  })
  const updatedConfig = {
    kb_id: "kb-1",
    name: "Docs Updated",
    description: "",
    status: "active",
    embedding_model_spec: null,
    embedding_available: false,
    settings: {
      chunker: "title" as const,
      title_method: "hierarchy" as const,
      target_level: 3,
      chunk_token_size: 1024,
      embedding_model_spec: null,
      top_k: 12,
      candidate_limit: 20,
      min_score: null,
      rerank: false
    }
  }
  vi.mocked(saveKnowledgeSettings).mockResolvedValue(updatedConfig)

  renderPage()
  await screen.findAllByText("manual.pdf")

  // Chat tab: send a question and verify maxLength
  fireEvent.click(screen.getByRole("tab", { name: "Knowledge Chat" }))
  const chatInput = screen.getByRole("textbox", { name: "Ask this knowledge base" })
  expect(chatInput.getAttribute("maxlength")).toBe("2000")
  fireEvent.change(chatInput, { target: { value: "Keep this chat" } })
  fireEvent.click(screen.getByRole("button", { name: "Send question" }))
  expect(await screen.findByText("Preserved chat answer")).toBeTruthy()

  // Search tab: execute search and verify maxLength
  fireEvent.click(screen.getByRole("tab", { name: "Search" }))
  const searchInput = screen.getByRole("textbox", { name: "Query" })
  expect(searchInput.getAttribute("maxlength")).toBe("2000")
  fireEvent.change(searchInput, { target: { value: "policy" } })
  fireEvent.click(screen.getByRole("button", { name: "Search collection" }))
  expect(await screen.findByText("Preserved search hit")).toBeTruthy()

  // Evaluation tab: type JSON draft
  fireEvent.click(screen.getByRole("tab", { name: "Evaluation" }))
  const evalInput = await screen.findByRole("textbox", { name: "Paste evaluation dataset JSON" })
  fireEvent.change(evalInput, { target: { value: '{"dataset_id":"draft-1"}' } })

  // Switch away and back to verify keepMounted preserves state
  fireEvent.click(screen.getByRole("tab", { name: "Documents" }))
  fireEvent.click(screen.getByRole("tab", { name: "Knowledge Chat" }))
  expect(screen.getByText("Preserved chat answer")).toBeTruthy()
  fireEvent.click(screen.getByRole("tab", { name: "Evaluation" }))
  expect(screen.getByRole("textbox", { name: "Paste evaluation dataset JSON" })).toHaveProperty("value", '{"dataset_id":"draft-1"}')
  fireEvent.click(screen.getByRole("tab", { name: "Search" }))
  expect(screen.getByText("Preserved search hit")).toBeTruthy()

  // Save settings and verify silent sync to SearchPanel & FilesPanel without wiping search results
  fireEvent.click(screen.getByRole("button", { name: "Configure knowledge base" }))
  const dialog = await screen.findByRole("dialog")
  await within(dialog).findByLabelText("Top K")
  vi.mocked(getKnowledgeSettings).mockResolvedValue(updatedConfig)
  fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Docs Updated" } })
  fireEvent.change(within(dialog).getByLabelText("Top K"), { target: { value: "12" } })
  fireEvent.click(within(dialog).getByRole("button", { name: "Save settings" }))

  await waitFor(() => expect(saveKnowledgeSettings).toHaveBeenCalledTimes(1))
  expect(await screen.findByRole("heading", { name: "Docs Updated", level: 1 })).toBeTruthy()
  await waitFor(() => expect(screen.getByRole("spinbutton", { name: "Top K" })).toHaveProperty("value", "12"))
  expect(screen.getByText("Preserved search hit")).toBeTruthy()

  fireEvent.click(screen.getByRole("tab", { name: "Documents" }))
  expect(await screen.findByText(/bound embedding model is disabled or unavailable/i)).toBeTruthy()
})
