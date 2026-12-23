import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { MemoryRouter, Route, Routes } from "react-router"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { ApiError, apiClient } from "@/api/client"
import { ArtifactCard } from "@/pages/chat/components/ArtifactCard"
import { Attachment } from "@/pages/chat/components/Attachment"
import { installBrowserStubs } from "@/test/browserStubs"

beforeEach(installBrowserStubs)
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

const file = {
  file_id: "file-1",
  file_name: "note.txt",
  file_size: 4,
  content_type: "text/plain",
  available: true,
  access_url: null,
}

const artifact = { path: "/workspace/outputs/note.txt", name: "note.txt", status: "generated" as const }
const button = (name: string) => screen.getByRole("button", { name })

it("previews by attachment ID, escapes HTML and downloads the original blob", async () => {
  const html = "<script>unsafe()</script>"
  const fetch = vi.spyOn(apiClient, "apiFetch").mockResolvedValue(new Response(html))
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {})
  render(<Attachment attachment={{ ...file, file_name: "note.html", content_type: "text/html" }} />)
  expect(fetch).not.toHaveBeenCalled()
  fireEvent.click(button("Preview note.html"))
  expect(await screen.findByText(html)).toBeTruthy()
  expect(screen.getByRole("dialog").querySelector("script")).toBeNull()
  expect(fetch).toHaveBeenCalledWith("/api/v1/agents/files/file-1/download",
    expect.objectContaining({ requiresAuth: true, cache: "no-store" }))
  fireEvent.click(button("Download"))
  expect(click).toHaveBeenCalledOnce()
  expect(fetch).toHaveBeenCalledOnce()
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:sandbox-preview")
})

it("keeps binary files download-only and saves the attachment by ID in the selected folder", async () => {
  const fetch = vi.spyOn(apiClient, "apiFetch")
  vi.spyOn(apiClient, "apiGet").mockResolvedValueOnce({
    entries: [{ name: "docs", path: "/workspace/docs", kind: "directory" }],
  }).mockResolvedValue({ entries: [] })
  const post = vi.spyOn(apiClient, "apiPost").mockResolvedValue({ path: "/workspace/docs/note.pdf" })
  render(
    <MemoryRouter initialEntries={["/t"]}>
      <Routes>
        <Route path="/:threadId" element={<Attachment attachment={{ ...file, file_name: "note.pdf" }} />} />
      </Routes>
    </MemoryRouter>,
  )
  fireEvent.click(button("Preview note.pdf"))
  fireEvent.click(await screen.findByRole("button", { name: "Save a copy of note.pdf" }))
  fireEvent.click(await screen.findByRole("button", { name: "docs" }))
  await screen.findByText("No subfolders")
  fireEvent.click(button("Save"))
  await waitFor(() => expect(post).toHaveBeenCalledWith("/api/sandbox/workspace/save-as", {
    thread_id: "t", file_id: file.file_id, destination: "/workspace/docs", name: "note.pdf",
  }, { requiresAuth: true }))
  expect(fetch).not.toHaveBeenCalled()
})

it("does not open unavailable attachments or fetch their objects", () => {
  const fetch = vi.spyOn(apiClient, "apiFetch")
  render(<Attachment attachment={{ ...file, available: false }} />)
  fireEvent.click(button("Preview note.txt"))
  expect(screen.queryByRole("dialog")).toBeNull()
  expect(fetch).not.toHaveBeenCalled()
})

it("preserves the artifact and lets the user change the name after a conflict", async () => {
  vi.spyOn(apiClient, "apiGet").mockResolvedValue({ entries: [] })
  const post = vi.spyOn(apiClient, "apiPost")
    .mockRejectedValueOnce(new ApiError("File exists", 409))
    .mockResolvedValueOnce({ path: "/workspace/copy.txt" })
  const updated = vi.fn()
  window.addEventListener("workspace-files-updated", updated, { once: true })
  render(<ArtifactCard artifact={artifact} threadId="t" />)
  fireEvent.click(button("Save a copy of note.txt"))
  await screen.findByText("No subfolders")
  fireEvent.click(button("Save"))
  expect((await screen.findByRole("alert")).textContent).toContain("already in use")
  expect(updated).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText("File name"), { target: { value: "copy.txt" } })
  fireEvent.click(button("Save"))
  await waitFor(() => expect(updated).toHaveBeenCalledOnce())
  expect(post).toHaveBeenLastCalledWith("/api/sandbox/workspace/save-as", {
    thread_id: "t", path: artifact.path, destination: "/workspace", name: "copy.txt",
  }, { requiresAuth: true })
})
