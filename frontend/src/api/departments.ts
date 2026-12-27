import { apiClient } from "@/api/client"

const root = "/api/admin/departments"

export interface DepartmentOption {
  id: number
  name: string
}

export interface Department extends DepartmentOption {
  description: string
  is_active: boolean
  created_at: string
  user_count: number
  knowledge_count: number
}

export interface DepartmentMember {
  id: number
  email: string
  uid: string
  is_active: boolean
  is_department_admin: boolean
  knowledge_role: "user" | "admin" | "superadmin"
}

export interface MemberPage {
  items: DepartmentMember[]
  total: number
}

export function listDepartments(signal: AbortSignal) {
  return apiClient.apiGet<Department[]>(root, { requiresAuth: true, signal })
}

export function listDepartmentOptions(signal: AbortSignal) {
  return apiClient.apiGet<DepartmentOption[]>("/api/knowledge/departments", { requiresAuth: true, signal })
}

export function createDepartment(data: { name: string; description: string; admin_email: string; admin_password?: string }) {
  return apiClient.apiPost<DepartmentOption, typeof data>(root, data, { requiresAuth: true })
}

function write(path: string, method: "PUT" | "PATCH" | "POST", data: object) {
  return apiClient.apiFetch(path, {
    method, requiresAuth: true, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  })
}

export function updateDepartment(id: number, details: { name: string; description: string }) {
  return write(root + "/" + id, "PUT", details)
}

export function setDepartmentActive(id: number, active: boolean) {
  return write(root + "/" + id, "PATCH", { is_active: active })
}

export function deleteDepartment(id: number) {
  return apiClient.apiDelete(root + "/" + id, { requiresAuth: true })
}

export const membersPageSize = 10

export function listDepartmentMembers(id: number, q: string, page: number, available: boolean, signal: AbortSignal) {
  const query = new URLSearchParams({ q, page: String(page), page_size: String(membersPageSize), available: String(available) })
  return apiClient.apiGet<MemberPage>(root + "/" + id + "/members?" + query, { requiresAuth: true, signal })
}

export type MemberAction = "add" | "remove" | "promote" | "demote"

export function changeMember(id: number, userId: number, action: MemberAction) {
  const path = root + "/" + id + "/members/" + userId
  if (action === "remove") return apiClient.apiDelete(path, { requiresAuth: true })
  return write(path, action === "add" ? "POST" : "PATCH", { is_department_admin: action === "promote" })
}
