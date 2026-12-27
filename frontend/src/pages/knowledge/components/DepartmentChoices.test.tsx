import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, expect, it, vi } from "vitest"

import { apiClient } from "@/api/client"
import { installBrowserStubs } from "@/test/browserStubs"
import { ManagedBaseDialog } from "./ManagedBaseDialog"

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it("shares one active directory and sends the selected read and management IDs", async () => {
  installBrowserStubs()
  const get = vi.spyOn(apiClient, "apiGet").mockResolvedValue([{ id: 2, name: "Design" }, { id: 3, name: "Labs" }])
  const save = vi.spyOn(apiClient, "apiFetch").mockResolvedValue(new Response())
  const base = {
    kb_id: "wiki", name: "Wiki", description: "", created_by: "owner", kb_type: "milvus",
    supports_documents: true, supports_document_read: true, can_manage: true,
    share_config: {
      version: 2 as const,
      read_scope: { access_level: "department" as const, department_ids: [2, 9] },
      manage_scope: { access_level: "department" as const, department_ids: [2] },
    },
  }
  render(<ManagedBaseDialog base={base} types={{ milvus: {} }} onClose={() => {}} onSaved={() => {}} />)
  expect(await screen.findByText("Unavailable department #9")).toBeTruthy()
  expect(get).toHaveBeenCalledExactlyOnceWith("/api/knowledge/departments", expect.objectContaining({ requiresAuth: true }))
  fireEvent.click(screen.getByRole("button", { name: "Remove" }))
  const manage = within(screen.getByRole("group", { name: "Management access" }))
  const read = within(screen.getByRole("group", { name: "Read access" }))
  fireEvent.click(manage.getByRole("checkbox", { name: "Labs" }))
  fireEvent.click(screen.getByRole("button", { name: "Save" }))
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Managers must also have read access.")
  expect(save).not.toHaveBeenCalled()
  fireEvent.click(read.getByRole("checkbox", { name: "Labs" }))
  fireEvent.click(screen.getByRole("button", { name: "Save" }))
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
  const scope = { access_level: "department", department_ids: [2, 3] }
  expect(JSON.parse(String(save.mock.calls[0][1].body)).share_config).toEqual({
    version: 2, read_scope: scope, manage_scope: scope,
  })
})
