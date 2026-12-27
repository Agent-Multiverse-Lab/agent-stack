import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { apiClient } from "@/api/client"
import { installBrowserStubs } from "@/test/browserStubs"
import { SettingsDepartments } from "./SettingsDepartments"

const root = "/api/admin/departments"
const row = { id: 2, name: "Research", description: "Knowledge", user_count: 1, knowledge_count: 2, is_active: true }
const member = { id: 9, uid: "test", email: "member@example.com", knowledge_role: "user", is_active: true, is_department_admin: false }

beforeEach(() => installBrowserStubs())
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

function button(name: string) {
  return screen.getByRole("button", { name })
}

function fill(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

it("retries, protects referenced departments, and edits details without admin fields", async () => {
  const get = vi.spyOn(apiClient, "apiGet").mockRejectedValueOnce(new Error())
    .mockResolvedValueOnce([row, { ...row, id: 1, name: "Default", user_count: 0, knowledge_count: 0 }])
    .mockResolvedValue([{ ...row, name: "New" }])
  const write = vi.spyOn(apiClient, "apiFetch").mockResolvedValue(new Response())
  render(<SettingsDepartments />)
  fireEvent.click(await screen.findByText("Retry"))
  await screen.findByText("Research")
  expect(button("Delete Research")).toHaveProperty("disabled", true)
  expect(button("Delete Default")).toHaveProperty("disabled", true)
  fireEvent.click(button("Edit Research"))
  expect(screen.queryByLabelText("Administrator email")).toBeNull()
  fill("Department name", "  New ")
  fill("Description", "")
  fireEvent.click(button("Save"))
  await screen.findByText("New")
  expect(write).toHaveBeenCalledWith(root + "/2", expect.objectContaining({
    method: "PUT", requiresAuth: true, body: JSON.stringify({ name: "New", description: "" }),
  }))
  expect(get).toHaveBeenCalledTimes(3)
})

it("checks confirmation and sends only the chosen account fields", async () => {
  vi.spyOn(apiClient, "apiGet").mockResolvedValue([])
  const post = vi.spyOn(apiClient, "apiPost").mockResolvedValue(row)
  render(<SettingsDepartments />)
  await screen.findByText("No departments yet")
  for (const existing of [false, true]) {
    fireEvent.click(button("Add department"))
    fill("Department name", "Research")
    fill("Administrator email", "member@example.com")
    if (existing) fireEvent.click(screen.getByRole("checkbox"))
    else {
      fill("Password", "example-one")
      fill("Confirm password", "example-two")
      fireEvent.click(button("Save"))
      expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Passwords do not match")
      expect(post).not.toHaveBeenCalled()
      fill("Confirm password", "example-one")
    }
    fireEvent.click(button("Save"))
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(post).toHaveBeenLastCalledWith(root, {
      name: "Research", description: "", admin_email: member.email, ...(!existing && { admin_password: "example-one" }),
    }, { requiresAuth: true })
  }
})

it("confirms status and deletion, preserving the failure when a reference appears", async () => {
  const empty = { ...row, user_count: 0, knowledge_count: 0 }
  vi.spyOn(apiClient, "apiGet").mockResolvedValueOnce([empty]).mockResolvedValue([{ ...empty, is_active: false }])
  const write = vi.spyOn(apiClient, "apiFetch").mockResolvedValue(new Response())
  const remove = vi.spyOn(apiClient, "apiDelete").mockRejectedValue(new Error("In use"))
  render(<SettingsDepartments />)
  await screen.findByText("Research")
  fireEvent.click(button("Disable Research"))
  fireEvent.click(button("Cancel"))
  expect(write).not.toHaveBeenCalled()
  fireEvent.click(button("Disable Research"))
  fireEvent.click(button("Disable"))
  await screen.findByText("Inactive")
  expect(write).toHaveBeenCalledWith(root + "/2", expect.objectContaining({ method: "PATCH", body: '{"is_active":false}' }))
  fireEvent.click(button("Delete Research"))
  fireEvent.click(button("Delete"))
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "In use")
  expect(remove).toHaveBeenCalledWith(root + "/2", { requiresAuth: true })
})

it("loads real member identifiers, confirms a grant and reloads the result", async () => {
  const get = vi.spyOn(apiClient, "apiGet").mockResolvedValueOnce([row])
    .mockResolvedValueOnce({ items: [member], total: 1 })
    .mockResolvedValue({ items: [{ ...member, is_department_admin: true }], total: 1 })
  const write = vi.spyOn(apiClient, "apiFetch").mockResolvedValue(new Response())
  render(<SettingsDepartments />)
  fireEvent.click(await screen.findByRole("button", { name: "Members of Research" }))
  await screen.findByText(member.email)
  expect(get.mock.calls[1][0]).toContain(root + "/2/members?")
  fireEvent.click(button("Make administrator"))
  expect(write).not.toHaveBeenCalled()
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Make administrator" }))
  await screen.findByText("Department administrator")
  expect(write).toHaveBeenCalledWith(root + "/2/members/9", expect.objectContaining({
    method: "PATCH", requiresAuth: true, body: '{"is_department_admin":true}',
  }))
})
