import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { apiClient, ApiError } from "@/api/client"
import { installBrowserStubs } from "@/test/browserStubs"
import { CatalogImportDialog } from "./CatalogImportDialog"
import { CatalogOcrDialog } from "./CatalogOcrDialog"
import { KnowledgeCatalog } from "./KnowledgeCatalog"

const options = {
  rapid_ocr: { name: "RapidOCR", extensions: [".pdf", ".png"] },
  deepseek_ocr: { name: "DeepSeek OCR", extensions: [".pdf", ".webp"] }
}
const base = {
  kb_id: "kb", name: "Docs", description: "", created_by: "owner",
  kb_type: "milvus", supports_documents: true, supports_document_read: true, can_manage: true
}
const auth = expect.objectContaining({ requiresAuth: true, signal: expect.anything() })
const button = (name: string | RegExp) => screen.getByRole("button", { name })

beforeEach(() => { installBrowserStubs() })
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

it("keeps OCR controls and requests out of the read-only catalog", async () => {
  const get = vi.spyOn(apiClient, "apiGet")
    .mockRejectedValueOnce(new ApiError("No admin access", 403))
    .mockResolvedValueOnce({ knowledge_bases: [base] })
  render(<KnowledgeCatalog personal={[]} />)
  await screen.findByText("Docs")
  expect(screen.queryByRole("button", { name: /OCR|Import/ })).toBeNull()
  expect(get).toHaveBeenCalledTimes(2)
})

it("loads the formats on demand and checks status only after the admin requests it", async () => {
  const get = vi.spyOn(apiClient, "apiGet")
    .mockResolvedValueOnce({ knowledge_bases: [] })
    .mockResolvedValueOnce({ kb_types: {} })
    .mockResolvedValueOnce(options)
    .mockResolvedValueOnce({ rapid_ocr: "healthy", deepseek_ocr: "configured" })
    .mockResolvedValueOnce({ rapid_ocr: "unhealthy", deepseek_ocr: "provider-secret" })
  render(<KnowledgeCatalog personal={[]} />)
  const open = await screen.findByRole("button", { name: "OCR engines" })
  expect(get).toHaveBeenCalledTimes(2)
  fireEvent.click(open)
  await screen.findByText(".pdf · .webp")
  expect(get).toHaveBeenLastCalledWith("/api/knowledge/ocr/options", auth)
  expect(screen.getAllByText("Not checked")).toHaveLength(2)
  fireEvent.click(button("Check OCR status"))
  await screen.findByText("Ready")
  expect(screen.getByText("Configured only")).toBeTruthy()
  expect(get).toHaveBeenLastCalledWith("/api/knowledge/ocr/health", auth)
  fireEvent.click(button("Check OCR status"))
  await screen.findByText("Health check failed")
  expect(screen.getByText("Status unknown")).toBeTruthy()
  expect(screen.queryByText(/provider-secret/)).toBeNull()
})

it("allows retry without exposing an error response and explains an empty engine list", async () => {
  vi.spyOn(apiClient, "apiGet")
    .mockRejectedValueOnce(new Error("secret-config"))
    .mockResolvedValueOnce({})
  render(<CatalogOcrDialog onClose={vi.fn()} />)
  await screen.findByText("Could not load OCR engines.")
  expect(screen.queryByText(/secret-config/)).toBeNull()
  fireEvent.click(button("Retry"))
  await screen.findByText(/server returned no OCR engines/)
  expect(button("Check OCR status")).toHaveProperty("disabled", true)
})

it("blocks incompatible formats and unavailable services for mixed uploads", async () => {
  vi.spyOn(apiClient, "apiGet")
    .mockResolvedValueOnce(options)
    .mockResolvedValueOnce({ rapid_ocr: "healthy", deepseek_ocr: "unavailable" })
  render(<CatalogImportDialog base={base} onClose={vi.fn()} onImported={vi.fn()} />)
  expect(screen.queryByText("OCR engine")).toBeNull()
  fireEvent.change(screen.getByLabelText("Upload files"), {
    target: { files: [new File(["a"], "scan.PDF"), new File(["b"], "photo.webp")] }
  })
  fireEvent.click(button(/OCR engine/))
  await screen.findByText("RapidOCR")
  expect(screen.queryByText("PDF text only")).toBeNull()
  expect(screen.getByText(/Unsupported formats in this import: .webp/)).toBeTruthy()
  expect(button("Select RapidOCR")).toHaveProperty("disabled", true)
  expect(button("Select DeepSeek OCR")).toHaveProperty("disabled", false)
  fireEvent.click(button("Check OCR status"))
  await screen.findByText("Unavailable")
  expect(button("Select DeepSeek OCR")).toHaveProperty("disabled", true)
  expect(screen.getByText(/No engine matches/)).toBeTruthy()
})

it("preserves the chosen OCR engine and staged files across registration retries", async () => {
  const get = vi.spyOn(apiClient, "apiGet").mockResolvedValueOnce(options)
  const post = vi.spyOn(apiClient, "apiPost")
    .mockResolvedValueOnce({ kb_id: "kb", stage_id: "s", filename: "scan.PDF" })
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({ added: 1, failed: 0, items: [{ item: "s" }], failed_items: [] })
  const imported = vi.fn()
  render(<CatalogImportDialog base={base} onClose={vi.fn()} onImported={imported} />)
  fireEvent.change(screen.getByLabelText("Upload files"), { target: { files: [new File(["a"], "scan.PDF")] } })
  fireEvent.click(button(/OCR engine/))
  await screen.findByText("PDF text only")
  fireEvent.click(await screen.findByRole("button", { name: "Select RapidOCR" }))
  fireEvent.click(button("Import"))
  await screen.findByText("offline")
  expect(button(/OCR engine/)).toHaveProperty("disabled", true)
  fireEvent.click(button("Retry"))
  await waitFor(() => expect(imported).toHaveBeenCalledOnce())
  expect(get).toHaveBeenCalledOnce()
  expect(post).toHaveBeenCalledTimes(3)
  expect(post.mock.calls[1]?.[1]).toEqual({
    items: ["s"], params: { auto_index: true, ocr_engine: "rapid_ocr", parser_method: "ocr" }
  })
  expect(post.mock.calls[2]?.[1]).toEqual(post.mock.calls[1]?.[1])
})
