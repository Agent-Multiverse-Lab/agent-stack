import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

import { ApiError, apiClient } from "@/api/client"
import { installBrowserStubs } from "@/test/browserStubs"
import { ManagedBaseDialog } from "./ManagedBaseDialog"

const path = "/api/knowledge/generate-description"
const types = { feishu: { create_params: { options: [
  { key: "token", type: "password", label: "Token", required: true },
] } } }
const existing = {
  kb_id: "wiki", name: "Wiki", description: "Current draft", created_by: "owner", kb_type: "feishu",
  supports_documents: false, supports_document_read: false, can_manage: true,
}

function open(base?: typeof existing) {
  const onClose = vi.fn()
  const onSaved = vi.fn()
  render(<ManagedBaseDialog base={base} types={types} onClose={onClose} onSaved={onSaved} />)
  return {
    name: screen.getByLabelText("Knowledge base name"),
    description: screen.getByLabelText("Description (optional)"),
    save: screen.getByRole("button", { name: "Save" }),
    onSaved, onClose,
  }
}

function button(name: string) {
  return screen.getByRole("button", { name })
}

beforeEach(() => { installBrowserStubs() })
afterEach(() => { cleanup(); vi.restoreAllMocks() })

it("generates only on request, excludes credentials and requires a separate decision before saving", async () => {
  const post = vi.spyOn(apiClient, "apiPost")
    .mockResolvedValueOnce({ status: "success", description: "  建议内容  " })
    .mockResolvedValueOnce({})
  const dialog = open()
  expect(button("Generate description")).toHaveProperty("disabled", true)
  fireEvent.change(dialog.name, { target: { value: " Wiki " } })
  fireEvent.change(screen.getByLabelText("Token"), { target: { value: "private-token" } })
  expect(screen.getByText(/sends the name and current description to the configured model/)).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(button("Generate description"))
  expect(await screen.findByText("建议内容")).toBeTruthy()
  expect(post).toHaveBeenCalledWith(path, { name: "Wiki", current_description: "" }, {
    requiresAuth: true, signal: expect.any(AbortSignal),
  })
  expect(dialog.description).toHaveProperty("value", "")
  expect(dialog.save).toHaveProperty("disabled", true)
  fireEvent.click(button("Use suggestion"))
  expect(dialog.description).toHaveProperty("value", "建议内容")
  expect(post).toHaveBeenCalledTimes(1)
  expect(dialog.onSaved).not.toHaveBeenCalled()
  fireEvent.click(dialog.save)
  await waitFor(() => expect(dialog.onSaved).toHaveBeenCalledTimes(1))
  expect(post).toHaveBeenLastCalledWith("/api/knowledge/knowledge-bases", {
    name: "Wiki", description: "建议内容", kb_type: "feishu", additional_params: { token: "private-token" },
  }, { requiresAuth: true })
})

it("keeps the current draft, can undo an accepted suggestion and invalidates previews after edits", async () => {
  const post = vi.spyOn(apiClient, "apiPost").mockResolvedValue({ status: "success", description: "Revised" })
  const dialog = open(existing)
  for (const action of ["Keep current draft", "Use suggestion"]) {
    fireEvent.click(button("Polish description"))
    expect(await screen.findByText("Revised")).toBeTruthy()
    expect(dialog.description).toHaveProperty("value", existing.description)
    fireEvent.click(button(action))
    if (action === "Use suggestion") {
      expect(dialog.description).toHaveProperty("value", "Revised")
      fireEvent.click(button("Restore previous draft"))
    }
    expect(dialog.description).toHaveProperty("value", existing.description)
    expect(dialog.save).toHaveProperty("disabled", false)
  }
  expect(post).toHaveBeenCalledWith(path, { name: "Wiki", current_description: existing.description }, {
    requiresAuth: true, signal: expect.any(AbortSignal),
  })
  fireEvent.click(button("Polish description"))
  await screen.findByText("Revised")
  fireEvent.change(dialog.description, { target: { value: "Manual edit" } })
  expect(screen.queryByText("Revised")).toBeNull()
  expect(screen.queryByRole("button", { name: "Use suggestion" })).toBeNull()
  expect(dialog.description).toHaveProperty("value", "Manual edit")
  expect(dialog.onSaved).not.toHaveBeenCalled()
})

it("ignores a late result after editing and restoring the name, including when a new request has succeeded", async () => {
  let resolve!: (value: unknown) => void
  const late = new Promise(done => { resolve = done })
  const post = vi.spyOn(apiClient, "apiPost").mockReturnValueOnce(late)
    .mockResolvedValueOnce({ status: "success", description: "Fresh" })
  const dialog = open(existing)
  fireEvent.click(button("Polish description"))
  expect(dialog.save).toHaveProperty("disabled", true)
  fireEvent.change(dialog.name, { target: { value: "Temporary" } })
  fireEvent.change(dialog.name, { target: { value: "Wiki" } })
  expect(post.mock.calls[0][2].signal?.aborted).toBe(true)
  fireEvent.click(button("Polish description"))
  await screen.findByText("Fresh")
  await act(async () => { resolve({ status: "success", description: "Stale" }); await late })
  expect(screen.queryByText("Stale")).toBeNull()
  fireEvent.click(button("Use suggestion"))
  expect(dialog.description).toHaveProperty("value", "Fresh")
})

it("cancels on draft edits, explicit cancellation and dialog closure", () => {
  const post = vi.spyOn(apiClient, "apiPost").mockReturnValue(new Promise(() => {}))
  const dialog = open(existing)
  fireEvent.click(button("Polish description"))
  fireEvent.change(dialog.description, { target: { value: "Later draft" } })
  fireEvent.click(button("Polish description"))
  fireEvent.click(button("Cancel generation"))
  expect(dialog.save).toHaveProperty("disabled", false)
  fireEvent.click(button("Polish description"))
  fireEvent.click(button("Cancel"))
  expect(dialog.onClose).toHaveBeenCalledTimes(1)
  expect(post.mock.calls.map(call => call[2].signal?.aborted)).toEqual([true, true, true])
})

it("rejects malformed responses and shows authorization errors without changing the draft", async () => {
  const post = vi.spyOn(apiClient, "apiPost")
  const dialog = open(existing)
  for (const result of [
    { status: "error", description: "Failure" }, { status: "success", description: ["part"] },
    { status: "success", description: " " }, { status: "success", description: "x".repeat(10001) }, null,
  ]) {
    post.mockResolvedValueOnce(result)
    fireEvent.click(button("Polish description"))
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "The model did not return a usable description.")
    expect(dialog.description).toHaveProperty("value", "Current draft")
  }
  post.mockRejectedValueOnce(new ApiError("Access denied", 403))
  fireEvent.click(button("Polish description"))
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Access denied")
  expect(dialog.description).toHaveProperty("value", "Current draft")
  expect(dialog.save).toHaveProperty("disabled", false)
})

it("hides model actions for read-only collections", () => {
  const post = vi.spyOn(apiClient, "apiPost")
  open({ ...existing, can_manage: false })
  expect(screen.queryByRole("button", { name: "Polish description" })).toBeNull()
  expect(post).not.toHaveBeenCalled()
})
