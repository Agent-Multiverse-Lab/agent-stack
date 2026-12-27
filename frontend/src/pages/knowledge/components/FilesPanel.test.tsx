import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

import {
  getKnowledgeSettings,
  getOriginalFile,
  listKnowledgeFiles,
  listKnowledgeFolders,
  listKnowledgeTasks,
  startKnowledgeTask,
  uploadKnowledgeFile
} from "@/api/knowledge"
import type { KnowledgeFile } from "@/api/knowledge"
import { FilesPanel } from "@/pages/knowledge/components/FilesPanel"
import { installBrowserStubs } from "@/test/browserStubs"

vi.mock("@/api/knowledge", () => ({
  deleteKnowledgeFile: vi.fn(),
  deleteKnowledgeFolder: vi.fn(),
  downloadKnowledgeFile: vi.fn(),
  getKnowledgeFileChunks: vi.fn(),
  getKnowledgeFileMarkdown: vi.fn(),
  getKnowledgeSettings: vi.fn(),
  getOriginalFile: vi.fn(),
  listKnowledgeFiles: vi.fn(),
  listKnowledgeFolders: vi.fn(),
  listKnowledgeTasks: vi.fn(),
  processPendingFiles: vi.fn(),
  reparseKnowledgeFile: vi.fn(),
  saveKnowledgeDownload: vi.fn(),
  saveKnowledgeFolder: vi.fn(),
  saveKnowledgeMarkdown: vi.fn(),
  startKnowledgeTask: vi.fn(),
  updateKnowledgeFile: vi.fn(),
  uploadKnowledgeFile: vi.fn()
}))

function makeFile(overrides: Partial<KnowledgeFile>): KnowledgeFile {
  return {
    file_id: "file-1",
    kb_id: "kb-1",
    folder_id: null,
    original_file_name: "manual.pdf",
    original_object_name: "orig/manual.pdf",
    markdown_object_name: null,
    content_type: "application/pdf",
    file_size: 1024,
    status: "uploaded",
    error_message: null,
    ...overrides
  }
}

beforeEach(() => {
  vi.resetAllMocks()
  installBrowserStubs()
  vi.mocked(getKnowledgeSettings).mockResolvedValue({
    kb_id: "kb-1",
    name: "Docs",
    description: "",
    status: "active",
    embedding_model_spec: null,
    embedding_available: true,
    settings: {
      chunker: "title",
      title_method: "hierarchy",
      target_level: 3,
      chunk_token_size: 1024,
      embedding_model_spec: null,
      top_k: 8,
      candidate_limit: 20,
      min_score: null,
      rerank: false
    }
  })
  vi.mocked(listKnowledgeTasks).mockResolvedValue([])
  vi.mocked(listKnowledgeFolders).mockResolvedValue([
    { folder_id: "folder-a", parent_id: null, name: "Folder A" },
    { folder_id: "folder-b", parent_id: null, name: "Folder B" }
  ])
  vi.mocked(startKnowledgeTask).mockImplementation(async (kbId, operation, fileIds) => ({
    task_id: "task-1",
    kb_id: kbId,
    operation,
    status: "pending",
    total: fileIds.length,
    completed: 0,
    results: [],
    report: null,
    error: null,
    created_at: "2026-01-01T00:00:00Z",
    finished_at: null
  }))
})

afterEach(() => {
  vi.useRealTimers()
  cleanup()
})

it("clears selectedIds when switching folder, status filter, or search query", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    makeFile({ file_id: "file-1", folder_id: "folder-a", original_file_name: "alpha.pdf", status: "uploaded" }),
    makeFile({ file_id: "file-2", folder_id: "folder-b", original_file_name: "beta.pdf", status: "indexed" })
  ])

  render(<FilesPanel kbId="kb-1" />)
  await screen.findByRole("button", { name: /alpha.pdf/ })

  // Select alpha.pdf, then switch folder -> selection clears
  fireEvent.click(screen.getByRole("checkbox", { name: "Select alpha.pdf" }))
  expect(screen.getByText("1 files selected")).toBeTruthy()
  fireEvent.click(await screen.findByRole("button", { name: "Folder B" }))
  expect(screen.queryByText(/files selected/)).toBeNull()

  // Select beta.pdf, then change status filter -> selection clears
  fireEvent.click(screen.getByRole("checkbox", { name: "Select beta.pdf" }))
  expect(screen.getByText("1 files selected")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Filter by status" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Indexed" }))
  expect(screen.queryByText(/files selected/)).toBeNull()

  // Select beta.pdf again, then change search query -> selection clears
  fireEvent.click(screen.getByRole("checkbox", { name: "Select beta.pdf" }))
  expect(screen.getByText("1 files selected")).toBeTruthy()
  fireEvent.change(screen.getByRole("textbox", { name: "Search files" }), { target: { value: "gamma" } })
  expect(screen.queryByText(/files selected/)).toBeNull()
})

it("prunes deleted file IDs from selectedIds during background polling", async () => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] })

  const file1 = makeFile({ file_id: "file-1", original_file_name: "first.pdf", status: "parsing" })
  const file2 = makeFile({ file_id: "file-2", original_file_name: "second.pdf", status: "uploaded" })

  vi.mocked(listKnowledgeFiles)
    .mockResolvedValueOnce([file1, file2])
    .mockResolvedValueOnce([{ ...file2, status: "uploaded" }])

  render(<FilesPanel kbId="kb-1" />)
  await screen.findByRole("button", { name: /first.pdf/ })

  fireEvent.click(screen.getByRole("checkbox", { name: "Select first.pdf" }))
  fireEvent.click(screen.getByRole("checkbox", { name: "Select second.pdf" }))
  expect(screen.getByText("2 files selected")).toBeTruthy()

  await act(async () => {
    await vi.advanceTimersByTimeAsync(3000)
  })

  await waitFor(() => expect(screen.getByText("1 files selected")).toBeTruthy())

  fireEvent.click(screen.getByRole("button", { name: "Batch delete" }))
  fireEvent.click(await screen.findByRole("button", { name: "Delete selected files" }))

  await waitFor(() =>
    expect(startKnowledgeTask).toHaveBeenCalledWith("kb-1", "delete", ["file-2"])
  )
})

it("pre-validates empty, oversized, and extension-aligned uploads with a single clean refresh", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    makeFile({ file_id: "file-1", original_file_name: "manual.pdf" })
  ])
  vi.mocked(uploadKnowledgeFile).mockResolvedValue({
    ...makeFile({ file_id: "file-new", original_file_name: "config.json" }),
    task_id: null
  })

  render(<FilesPanel kbId="kb-1" />)
  await screen.findByRole("button", { name: /manual.pdf/ })
  const callsBeforeUpload = vi.mocked(listKnowledgeFiles).mock.calls.length

  const validJson = new File(['{"k":"v"}'], "config.json", { type: "application/json" })
  const validZip = new File(["zipdata"], "archive.zip", { type: "application/zip" })
  const validXls = new File(["sheet"], "report.xls")
  const emptyFile = new File([], "empty.txt", { type: "text/plain" })
  const oversizedFile = new File(["x"], "huge.pdf", { type: "application/pdf" })
  Object.defineProperty(oversizedFile, "size", { value: 100 * 1024 * 1024 + 1 })
  const unsupportedFile = new File(["bin"], "tool.exe")

  fireEvent.change(screen.getByLabelText("Choose files to upload"), {
    target: { files: [validJson, emptyFile, oversizedFile, unsupportedFile, validZip, validXls] }
  })

  await waitFor(() => expect(uploadKnowledgeFile).toHaveBeenCalledTimes(3))
  expect(uploadKnowledgeFile).toHaveBeenNthCalledWith(1, "kb-1", validJson, null)
  expect(uploadKnowledgeFile).toHaveBeenNthCalledWith(2, "kb-1", validZip, null)
  expect(uploadKnowledgeFile).toHaveBeenNthCalledWith(3, "kb-1", validXls, null)

  await waitFor(() => expect(vi.mocked(listKnowledgeFiles).mock.calls.length).toBe(callsBeforeUpload + 1))
  expect(screen.queryByRole("status", { name: "Loading files" })).toBeNull()
})

it("silently refreshes knowledge settings when settingsVersion increments", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    makeFile({ file_id: "file-1", original_file_name: "manual.pdf", status: "parsed" })
  ])

  const { rerender } = render(<FilesPanel kbId="kb-1" settingsVersion={0} />)
  await screen.findByRole("button", { name: /manual.pdf/ })
  expect(screen.queryByText(/bound embedding model is disabled or unavailable/i)).toBeNull()
  const fileReadsBeforeSync = vi.mocked(listKnowledgeFiles).mock.calls.length

  const current = await vi.mocked(getKnowledgeSettings)("kb-1")
  vi.mocked(getKnowledgeSettings).mockResolvedValue({ ...current, embedding_available: false })

  rerender(<FilesPanel kbId="kb-1" settingsVersion={1} />)
  expect(await screen.findByText(/bound embedding model is disabled or unavailable/i)).toBeTruthy()
  expect(vi.mocked(listKnowledgeFiles).mock.calls.length).toBe(fileReadsBeforeSync)
})

it("sorts documents by the visible columns without changing selection or server order", async () => {
  const files = [
    makeFile({ file_id: "a", original_file_name: "page10.pdf", file_size: 300, status: "uploaded", created_at: "2026-01-01" }),
    makeFile({ file_id: "b", original_file_name: "page2.pdf", file_size: 1200, status: "indexed", updated_at: "2026-02-01" })
  ]
  vi.mocked(listKnowledgeFiles).mockResolvedValue(files)
  render(<FilesPanel kbId="kb-1" />)
  const selected = await screen.findByRole("checkbox", { name: "Select page10.pdf" })
  fireEvent.click(selected)
  const first = () => screen.getAllByRole("row")[1]!.textContent
  const sort = (name: string) => fireEvent.click(screen.getByRole("button", { name }))
  sort("Document")
  expect(first()).toContain("page2.pdf")
  expect(screen.getByRole("columnheader", { name: "Document" }).getAttribute("aria-sort")).toBe("ascending")
  sort("Size")
  expect(first()).toContain("page10.pdf")
  sort("Size")
  expect(first()).toContain("page2.pdf")
  sort("Size")
  expect(first()).toContain("page10.pdf")
  sort("Status")
  expect(first()).toContain("page2.pdf")
  sort("Updated")
  expect(first()).toContain("page10.pdf")
  expect(selected.getAttribute("aria-checked")).toBe("true")
  expect(listKnowledgeFiles).toHaveBeenCalledTimes(1)
  expect(files[0]?.file_id).toBe("a")
})

it("finds files outside the current folder and opens the matched path with stale filters cleared", async () => {
  vi.mocked(getOriginalFile).mockResolvedValue(new Blob(["manual"]))
  vi.mocked(listKnowledgeFolders).mockResolvedValue([
    { folder_id: "f1", parent_id: null, name: "Team" },
    { folder_id: "f2", parent_id: "f1", name: "Manuals" }
  ])
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    makeFile({ file_id: "first", folder_id: "f1", original_file_name: "other.pdf" }),
    makeFile({ file_id: "second", folder_id: "f2", original_file_name: "manual.pdf" })
  ])
  render(<FilesPanel kbId="kb-1" />)
  fireEvent.click(await screen.findByRole("button", { name: "Team" }))
  fireEvent.change(screen.getByRole("textbox", { name: "Search files" }), { target: { value: "MANU" } })
  expect(screen.getByText("No matching documents")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Search all folders" }))
  const input = await screen.findByRole("textbox", { name: "File name" })
  expect(screen.getByText("Root folder / Team / Manuals")).toBeTruthy()
  fireEvent.keyDown(input, { key: "Enter" })
  expect(await screen.findByRole("region", { name: "Document preview" })).toBeTruthy()
  expect(screen.getByRole("checkbox", { name: "Select manual.pdf" })).toBeTruthy()
  expect(screen.queryByRole("checkbox", { name: "Select other.pdf" })).toBeNull()
  expect(listKnowledgeFiles).toHaveBeenCalledTimes(1)
})

it("stages upload-only files and retries just the failed subset", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([])
  vi.mocked(uploadKnowledgeFile).mockResolvedValueOnce({ ...makeFile({}), task_id: null })
    .mockRejectedValueOnce(new Error("failed"))
    .mockResolvedValue({ ...makeFile({}), task_id: null })
  render(<FilesPanel kbId="kb-1" />)
  fireEvent.click(await screen.findByRole("button", { name: "Folder B" }))
  fireEvent.click(screen.getByRole("button", { name: "Upload options" }))
  const first = new File(["ok"], "first.pdf")
  const second = new File(["oops"], "second.pdf")
  fireEvent.change(await screen.findByLabelText("Add files to upload"), { target: { files: [first, second] } })
  fireEvent.click(screen.getByRole("checkbox", { name: "Parse after upload" }))
  fireEvent.click(screen.getByRole("button", { name: "Upload 2 files" }))
  expect(await screen.findByRole("alert")).toBeTruthy()
  expect(uploadKnowledgeFile).toHaveBeenNthCalledWith(1, "kb-1", first, "folder-b", { auto_parse: false })
  expect(screen.queryByText("first.pdf")).toBeNull()
  fireEvent.click(screen.getByRole("checkbox", { name: "Parse after upload" }))
  fireEvent.click(screen.getByRole("checkbox", { name: "Build index after parsing" }))
  fireEvent.click(screen.getByRole("button", { name: "Upload 1 file" }))
  await waitFor(() => expect(uploadKnowledgeFile).toHaveBeenNthCalledWith(3, "kb-1", second, "folder-b", { auto_parse: true, auto_index: true }))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
})

it("passes parsing overrides for selected documents without changing the collection settings", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    makeFile({ file_id: "a" }), makeFile({ file_id: "b", original_file_name: "news.html" })
  ])
  render(<FilesPanel kbId="kb-1" />)
  fireEvent.click(await screen.findByRole("checkbox", { name: "Select all visible files" }))
  fireEvent.click(screen.getByRole("button", { name: "Processing options" }))
  fireEvent.click(await screen.findByRole("checkbox", { name: "Use RapidOCR for PDFs and images" }))
  fireEvent.click(screen.getByRole("checkbox", { name: "Extract plain text from HTML" }))
  fireEvent.click(screen.getByRole("button", { name: "Start parsing" }))
  await waitFor(() => expect(startKnowledgeTask).toHaveBeenCalledWith("kb-1", "parse", ["a", "b"], {
    auto_index: false, ocr_engine: "rapid_ocr", html_text_only: true
  }))
})

it("submits a custom separator and numeric chunk settings for a parsed file", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([makeFile({ status: "parsed" })])
  render(<FilesPanel kbId="kb-1" />)
  fireEvent.click(await screen.findByRole("button", { name: "Open file actions" }))
  fireEvent.click(await screen.findByRole("menuitem", { name: "Processing options" }))
  fireEvent.click(await screen.findByRole("combobox", { name: "Chunk preset" }))
  const option = await screen.findByRole("option", { name: "Strict separator" })
  fireEvent.pointerDown(option)
  fireEvent.click(option)
  fireEvent.change(screen.getByLabelText("Tokens per chunk"), { target: { value: "768" } })
  fireEvent.change(screen.getByLabelText("Overlap (%)"), { target: { value: "12" } })
  fireEvent.change(screen.getByLabelText("Delimiter"), { target: { value: "###" } })
  fireEvent.click(screen.getByRole("button", { name: "Build index" }))
  await waitFor(() => expect(startKnowledgeTask).toHaveBeenCalledWith("kb-1", "index", ["file-1"], {
    chunk_preset_id: "separator",
    chunk_parser_config: { chunk_token_num: 768, overlapped_percent: 12, delimiter: "###" }
  }))
})
