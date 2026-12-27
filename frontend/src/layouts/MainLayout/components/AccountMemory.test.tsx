import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { saveAccessToken } from "@/api/session"
import { installBrowserStubs } from "@/test/browserStubs"
import { AccountMemory } from "./AccountMemory"

const request = vi.fn<typeof fetch>()
const initial = { revision: 2, content: "original", enable_memory: false }
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }))

beforeEach(() => {
  installBrowserStubs()
  saveAccessToken("alice")
  vi.stubGlobal("fetch", request)
})

afterEach(() => {
  cleanup()
  localStorage.clear()
  vi.unstubAllGlobals()
  vi.resetAllMocks()
})

it("keeps disabled notes accessible, persists the switch independently, then edits and confirms clearing", async () => {
  let data = initial
  request.mockImplementation(async (url, options) => {
    expect(url).toBe("/api/auth/me/memory")
    expect(new Headers(options?.headers).get("Authorization")).toBe("Bearer alice")
    if (options?.method === "POST") {
      const change = JSON.parse(String(options.body))
      expect(change.revision).toBe(data.revision)
      data = { ...data, ...change, revision: data.revision + 1 }
    }
    return Response.json(data)
  })
  render(<AccountMemory accessToken="alice" />)
  const toggle = await screen.findByRole("switch", { name: "Use memory across chats" })
  expect(toggle.getAttribute("aria-checked")).toBe("false")
  click("View memory")
  const notes = screen.getByLabelText("/agents/MEMORY.md")
  expect((notes as HTMLTextAreaElement).value).toBe("original")
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.change(notes, { target: { value: "edited" } })
  fireEvent.click(toggle)
  await waitFor(() => expect(toggle.getAttribute("aria-checked")).toBe("true"))
  expect(data).toEqual({ ...initial, enable_memory: true, revision: 3 })
  click("Save memory")
  await screen.findByRole("button", { name: "View memory" })
  expect(data.content).toBe("edited")
  click("View memory")
  click("Clear memory")
  expect(data.content).toBe("edited")
  click("Confirm clear")
  await screen.findByRole("button", { name: "View memory" })
  expect(data).toEqual({ content: "", revision: 5, enable_memory: true })
})

it("preserves a conflicting draft and only replaces it on explicit reload", async () => {
  request.mockResolvedValueOnce(Response.json(initial))
    .mockResolvedValueOnce(Response.json({}, { status: 409 }))
    .mockResolvedValueOnce(Response.json({ ...initial, revision: 3, content: "other edit" }))
  render(<AccountMemory accessToken="alice" />)
  fireEvent.click(await screen.findByRole("button", { name: "View memory" }))
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "draft" } })
  click("Save memory")
  const reload = await screen.findByRole("button", { name: "Reload memory" })
  expect(screen.getByDisplayValue("draft")).toBeTruthy()
  fireEvent.click(reload)
  fireEvent.click(await screen.findByRole("button", { name: "View memory" }))
  expect(screen.getByDisplayValue("other edit")).toBeTruthy()
})

it("retries a failed load and never sends an old draft with another account token", async () => {
  request.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(Response.json(initial))
  render(<AccountMemory accessToken="alice" />)
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }))
  fireEvent.click(await screen.findByRole("button", { name: "View memory" }))
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "private" } })
  saveAccessToken("bob")
  click("Save memory")
  await screen.findByRole("button", { name: "Reload memory" })
  expect(request).toHaveBeenCalledTimes(2)
})
