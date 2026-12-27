import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

import {
  getKnowledgeSettings,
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
