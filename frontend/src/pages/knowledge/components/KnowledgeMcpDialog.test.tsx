import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

import { apiClient } from "@/api/client"
import { installBrowserStubs } from "@/test/browserStubs"
import { KnowledgeMcpButton } from "./KnowledgeMcpDialog"

const endpoint = "/api/knowledge/bases/kb%20one/mcp-keys"
const auth = { requiresAuth: true }
const key = { id: "id", prefix: "kbmcp_abc", name: "Notebook", created_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-08T00:00:00Z" }
const token = "kbmcp_abc_only_returned_once"
const copy = vi.fn()

beforeEach(() => {
  installBrowserStubs()
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: copy.mockResolvedValue(undefined) } })
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  copy.mockReset()
  Reflect.deleteProperty(navigator, "clipboard")
})

function open() {
  render(<KnowledgeMcpButton kbId="kb one" name="Research" />)
  fireEvent.click(screen.getByRole("button", { name: "MCP access" }))
}

it("copies the endpoint and issues a scoped key without redisplaying it after close", async () => {
  const get = vi.spyOn(apiClient, "apiGet").mockResolvedValueOnce([]).mockResolvedValueOnce([key])
  const post = vi.spyOn(apiClient, "apiPost").mockResolvedValue({ ...key, token })
  open()
  await screen.findByText("No unexpired MCP keys")
  expect(get).toHaveBeenCalledWith(endpoint, auth)
  expect(screen.getByText("Authorization: Bearer <API Key>")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Copy Streamable HTTP endpoint" }))
  expect(copy).toHaveBeenCalledWith(window.location.origin + "/api/mcp")
  fireEvent.change(screen.getByLabelText("MCP key name"), { target: { value: " Notebook " } })
  fireEvent.change(screen.getByLabelText("Validity (days)"), { target: { value: "366" } })
  expect(screen.getByRole("button", { name: "Create MCP key" })).toHaveProperty("disabled", true)
  fireEvent.change(screen.getByLabelText("Validity (days)"), { target: { value: "7" } })
  fireEvent.click(screen.getByRole("button", { name: "Create MCP key" }))
  expect(await screen.findByText(token)).toBeTruthy()
  expect(post).toHaveBeenCalledWith(endpoint, { name: "Notebook", ttl_days: 7 }, auth)
  fireEvent.click(screen.getByRole("button", { name: "Copy New MCP key" }))
  expect(copy).toHaveBeenLastCalledWith(token)
  fireEvent.click(screen.getByRole("button", { name: "Close" }))
  expect(screen.queryByText(token)).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "MCP access" }))
  await screen.findByText("Notebook")
  expect(screen.queryByText(token)).toBeNull()
})

it("requires confirmation before revocation, preserving keys on errors", async () => {
  vi.spyOn(apiClient, "apiGet").mockRejectedValueOnce(new Error("private")).mockResolvedValueOnce([key])
  const remove = vi.spyOn(apiClient, "apiDelete").mockRejectedValueOnce(new Error("private")).mockResolvedValueOnce(undefined)
  open()
  await screen.findByRole("alert")
  expect(screen.queryByRole("button", { name: "Create MCP key" })).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  fireEvent.click(await screen.findByRole("button", { name: "Revoke MCP key" }))
  expect(remove).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole("button", { name: "Confirm revocation" }))
  await screen.findByRole("alert")
  expect(screen.getByText("Notebook")).toBeTruthy()
  expect(screen.queryByText("private")).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Confirm revocation" }))
  await waitFor(() => expect(screen.queryByText("Notebook")).toBeNull())
  expect(remove).toHaveBeenCalledWith(endpoint + "/id", auth)
})
