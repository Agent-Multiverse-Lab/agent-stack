import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"

import { getKnowledgeFileChunks, listKnowledgeFiles } from "@/api/knowledge"
import type { KnowledgeFile, KnowledgeFileChunksResponse } from "@/api/knowledge"
import { ChunksPanel } from "@/pages/knowledge/components/ChunksPanel"
import { FileChunksDialog } from "@/pages/knowledge/components/FileChunksDialog"
import { installBrowserStubs } from "@/test/browserStubs"

vi.mock("@/api/knowledge", () => ({
  getKnowledgeFileChunks: vi.fn(),
  getKnowledgeFileMarkdown: vi.fn(),
  getOriginalFile: vi.fn(),
  listKnowledgeFiles: vi.fn(),
  reparseKnowledgeFile: vi.fn(),
  saveKnowledgeDownload: vi.fn(),
  saveKnowledgeMarkdown: vi.fn()
}))

function makeFile(overrides: Partial<KnowledgeFile>): KnowledgeFile {
  return {
    file_id: "file-a",
    kb_id: "kb-1",
    original_file_name: "file-a.pdf",
    original_object_name: "orig/file-a.pdf",
    markdown_object_name: "parsed/file-a.md",
    content_type: "application/pdf",
    file_size: 1024,
    status: "indexed",
    error_message: null,
    ...overrides
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

beforeEach(() => {
  vi.resetAllMocks()
  installBrowserStubs()
})

afterEach(cleanup)

it("discards stale loadMore chunks when switching files in ChunksPanel", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    makeFile({ file_id: "file-a", original_file_name: "alpha.pdf" }),
    makeFile({ file_id: "file-b", original_file_name: "beta.pdf" })
  ])

  const staleLoadMore = deferred<KnowledgeFileChunksResponse>()
  vi.mocked(getKnowledgeFileChunks).mockImplementation((_kbId, fileId, _limit, offset) => {
    if (fileId === "file-a" && offset === 0) {
      return Promise.resolve({
        file_id: "file-a",
        chunks: [{ chunk_id: "a-0", chunk_index: 0, content: "Alpha chunk 1", metadata: {} }],
        has_more: true
      })
    }
    if (fileId === "file-a" && offset === 1) {
      return staleLoadMore.promise
    }
    return Promise.resolve({
      file_id: "file-b",
      chunks: [{ chunk_id: "b-0", chunk_index: 0, content: "Beta chunk 1", metadata: {} }],
      has_more: false
    })
  })

  render(<ChunksPanel kbId="kb-1" />)
  expect(await screen.findByText("Alpha chunk 1", { selector: "pre" })).toBeTruthy()

  fireEvent.click(screen.getByRole("button", { name: "Load more chunks" }))
  fireEvent.click(screen.getByRole("button", { name: /beta.pdf/ }))
  expect(await screen.findByText("Beta chunk 1", { selector: "pre" })).toBeTruthy()

  await act(async () => {
    staleLoadMore.resolve({
      file_id: "file-a",
      chunks: [{ chunk_id: "a-1", chunk_index: 1, content: "Stale alpha chunk 2", metadata: {} }],
      has_more: false
    })
  })

  expect(screen.getByText("Beta chunk 1", { selector: "pre" })).toBeTruthy()
  expect(screen.queryByText("Stale alpha chunk 2")).toBeNull()
})

it("separates chunk error from file list error, clears it on file switch, and retries chunks", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    makeFile({ file_id: "file-a", original_file_name: "alpha.pdf" }),
    makeFile({ file_id: "file-b", original_file_name: "beta.pdf" })
  ])

  vi.mocked(getKnowledgeFileChunks)
    .mockRejectedValueOnce(new Error("Chunk service down"))
    .mockResolvedValueOnce({
      file_id: "file-a",
      chunks: [{ chunk_id: "a-0", chunk_index: 0, content: "Recovered alpha chunk", metadata: {} }],
      has_more: true
    })
    .mockRejectedValueOnce(new Error("Page 2 failed"))
    .mockResolvedValueOnce({
      file_id: "file-a",
      chunks: [{ chunk_id: "a-1", chunk_index: 1, content: "Alpha page 2", metadata: {} }],
      has_more: false
    })
    .mockResolvedValueOnce({
      file_id: "file-b",
      chunks: [{ chunk_id: "b-0", chunk_index: 0, content: "Beta chunk", metadata: {} }],
      has_more: false
    })

  render(<ChunksPanel kbId="kb-1" />)
  expect(await screen.findByText("Chunk service down")).toBeTruthy()
  expect(listKnowledgeFiles).toHaveBeenCalledTimes(1)

  // Retry actually refetches chunks without needing to reload files
  fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  expect(await screen.findByText("Recovered alpha chunk", { selector: "pre" })).toBeTruthy()
  expect(listKnowledgeFiles).toHaveBeenCalledTimes(1)
  expect(getKnowledgeFileChunks).toHaveBeenNthCalledWith(2, "kb-1", "file-a", 20, 0)

  // loadMore failure keeps already-loaded chunks visible and allows inline Retry
  fireEvent.click(screen.getByRole("button", { name: "Load more chunks" }))
  expect(await screen.findByText("Page 2 failed")).toBeTruthy()
  expect(screen.getByText("Recovered alpha chunk", { selector: "pre" })).toBeTruthy()

  fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  expect(await screen.findByText("Alpha page 2")).toBeTruthy()
  expect(screen.getByText("Recovered alpha chunk", { selector: "pre" })).toBeTruthy()
  expect(getKnowledgeFileChunks).toHaveBeenNthCalledWith(4, "kb-1", "file-a", 20, 1)

  // Switching files loads file-b cleanly without leftover error
  fireEvent.click(screen.getByRole("button", { name: /beta.pdf/ }))
  expect(await screen.findByText("Beta chunk", { selector: "pre" })).toBeTruthy()
  expect(screen.queryByRole("alert")).toBeNull()
})

it("clears chunk error immediately when switching to another file in ChunksPanel", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    makeFile({ file_id: "file-a", original_file_name: "alpha.pdf" }),
    makeFile({ file_id: "file-b", original_file_name: "beta.pdf" })
  ])

  vi.mocked(getKnowledgeFileChunks)
    .mockRejectedValueOnce(new Error("Alpha chunks broken"))
    .mockResolvedValueOnce({
      file_id: "file-b",
      chunks: [{ chunk_id: "b-0", chunk_index: 0, content: "Beta ok", metadata: {} }],
      has_more: false
    })

  render(<ChunksPanel kbId="kb-1" />)
  expect(await screen.findByText("Alpha chunks broken")).toBeTruthy()

  fireEvent.click(screen.getByRole("button", { name: /beta.pdf/ }))
  expect(await screen.findByText("Beta ok", { selector: "pre" })).toBeTruthy()
  expect(screen.queryByText("Alpha chunks broken")).toBeNull()
})

it("retries initial load and loadMore in FileChunksDialog while dropping stale responses on switch or close", async () => {
  const staleLoadMore = deferred<KnowledgeFileChunksResponse>()
  const staleAfterClose = deferred<KnowledgeFileChunksResponse>()
  vi.mocked(getKnowledgeFileChunks)
    .mockRejectedValueOnce(new Error("Dialog load failed"))
    .mockResolvedValueOnce({
      file_id: "file-a",
      chunks: [{ chunk_id: "a-0", chunk_index: 0, content: "Dialog alpha 1", metadata: {} }],
      has_more: true
    })
    .mockRejectedValueOnce(new Error("Dialog loadMore failed"))
    .mockReturnValueOnce(staleLoadMore.promise)
    .mockResolvedValueOnce({
      file_id: "file-b",
      chunks: [{ chunk_id: "b-0", chunk_index: 0, content: "Dialog beta 1", metadata: {} }],
      has_more: false
    })
    .mockReturnValueOnce(staleAfterClose.promise)

  const onOpenChange = vi.fn()
  const { rerender } = render(
    <FileChunksDialog kbId="kb-1" fileId="file-a" fileName="alpha.pdf" open onOpenChange={onOpenChange} />
  )

  const dialog = await screen.findByRole("dialog")
  expect(await within(dialog).findByText("Dialog load failed")).toBeTruthy()
  expect(within(dialog).getAllByRole("button", { name: "Close" }).length).toBeGreaterThan(0)

  // Initial load Retry succeeds
  fireEvent.click(within(dialog).getByRole("button", { name: "Retry" }))
  expect(await within(dialog).findByText("Dialog alpha 1", { selector: "pre" })).toBeTruthy()

  // loadMore fails -> preserves loaded chunk and shows inline Retry
  fireEvent.click(within(dialog).getByRole("button", { name: "Load more chunks" }))
  expect(await within(dialog).findByText("Dialog loadMore failed")).toBeTruthy()
  expect(within(dialog).getByText("Dialog alpha 1", { selector: "pre" })).toBeTruthy()

  // Start retry of loadMore, then switch dialog to file-b before it resolves
  fireEvent.click(within(dialog).getByRole("button", { name: "Retry" }))
  rerender(
    <FileChunksDialog kbId="kb-1" fileId="file-b" fileName="beta.pdf" open onOpenChange={onOpenChange} />
  )
  expect(await within(dialog).findByText("Dialog beta 1", { selector: "pre" })).toBeTruthy()

  await act(async () => {
    staleLoadMore.resolve({
      file_id: "file-a",
      chunks: [{ chunk_id: "a-1", chunk_index: 1, content: "Stale dialog alpha 2", metadata: {} }],
      has_more: false
    })
  })

  expect(within(dialog).getByText("Dialog beta 1", { selector: "pre" })).toBeTruthy()
  expect(within(dialog).queryByText("Stale dialog alpha 2")).toBeNull()

  // Switching to file-c and closing before it resolves drops the stale response
  rerender(
    <FileChunksDialog kbId="kb-1" fileId="file-c" fileName="gamma.pdf" open onOpenChange={onOpenChange} />
  )
  rerender(
    <FileChunksDialog kbId="kb-1" fileId={null} fileName={null} open={false} onOpenChange={onOpenChange} />
  )
  await act(async () => {
    staleAfterClose.resolve({
      file_id: "file-c",
      chunks: [{ chunk_id: "c-0", chunk_index: 0, content: "Stale after close", metadata: {} }],
      has_more: false
    })
  })
  await waitFor(() => expect(screen.queryByText("Stale after close")).toBeNull())
})

it("copies the selected chunk ID and full text", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText }
  })
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    makeFile({ file_id: "file-a", original_file_name: "alpha.pdf" })
  ])
  vi.mocked(getKnowledgeFileChunks).mockResolvedValue({
    file_id: "file-a",
    chunks: [{ chunk_id: "file-a:0", chunk_index: 0, content: "Chunk text", metadata: {} }],
    has_more: false
  })

  render(<ChunksPanel kbId="kb-1" />)
  expect(await screen.findByText("Chunk text", { selector: "pre" })).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Copy chunk ID" }))
  await waitFor(() => expect(writeText).toHaveBeenCalledWith("file-a:0"))
  fireEvent.click(screen.getByRole("button", { name: "Copy chunk text" }))
  await waitFor(() => expect(writeText).toHaveBeenLastCalledWith("Chunk text"))
})

it("filters loaded chunks by text and ID and retains the selection across pages", async () => {
  vi.mocked(listKnowledgeFiles).mockResolvedValue([makeFile({})])
  vi.mocked(getKnowledgeFileChunks).mockResolvedValueOnce({
    file_id: "file-a",
    chunks: [
      { chunk_id: "abc", chunk_index: 0, content: "Alpha", metadata: {} },
      { chunk_id: "def", chunk_index: 1, content: "Long excerpt ".repeat(40) + "Beta", metadata: {} }
    ],
    has_more: true
  }).mockResolvedValueOnce({
    file_id: "file-a",
    chunks: [{ chunk_id: "ghi", chunk_index: 2, content: "Gamma", metadata: {} }],
    has_more: false
  })

  render(<ChunksPanel kbId="kb-1" />)
  const input = await screen.findByRole("textbox", { name: "Search loaded chunks" })
  const fullText = () => screen.getByRole("region", { name: "Full chunk text" })
  expect(fullText().textContent).toContain("Alpha")

  fireEvent.click(screen.getByRole("button", { name: /Chunk 2/ }))
  expect(fullText().textContent).toContain("Beta")
  fireEvent.change(input, { target: { value: " ABC " } })
  expect(fullText().textContent).toContain("Alpha")
  fireEvent.change(input, { target: { value: "bETA" } })
  expect(fullText().textContent).toContain("Beta")
  fireEvent.change(input, { target: { value: "Gamma" } })
  expect(screen.getByText("No matching chunks")).toBeTruthy()
  expect(screen.queryByRole("region", { name: "Full chunk text" })).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Load more chunks" }))
  expect(await screen.findByText("Gamma", { selector: "pre" })).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Clear search" }))
  expect(fullText().textContent).toContain("Beta")
  expect(getKnowledgeFileChunks).toHaveBeenCalledTimes(2)
})
