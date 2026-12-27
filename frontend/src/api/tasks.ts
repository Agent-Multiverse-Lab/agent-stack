import { apiClient } from "@/api/client"

export type TaskStatus = "pending" | "running" | "completed" | "failed" | "cancelled"
export type TaskOperation = "parse" | "index" | "extract" | "delete" | "evaluate" | "benchmark" | "evaluation_run"

export interface TaskView {
  task_id: string
  kb_id: string
  operation: string
  status: TaskStatus
  stage: string
  cancel_requested: boolean
  attempts: number
  file_ids: string[]
  file_names: Record<string, string>
  total: number
  completed: number
  failed: number
  error: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export interface TaskDetail extends TaskView {
  results: Record<string, unknown>[]
  report: Record<string, unknown> | null
}

export type TaskListItem = TaskView & { kb_name: string }
export type TaskCounts = Partial<Record<TaskStatus, number>>
export type TaskFilters = { q?: string; kb_id?: string; operation?: TaskOperation }

function queryString(filters: TaskFilters) {
  const params = new URLSearchParams()
  if (filters.q?.trim()) params.set("q", filters.q.trim())
  if (filters.kb_id) params.set("kb_id", filters.kb_id)
  if (filters.operation) params.set("operation", filters.operation)
  return params
}

export function listTasks(filters: TaskFilters & { status?: TaskStatus; limit: number; offset: number }, signal: AbortSignal) {
  const params = queryString(filters)
  if (filters.status) params.set("status", filters.status)
  params.set("limit", String(filters.limit))
  params.set("offset", String(filters.offset))
  return apiClient.apiGet<TaskListItem[]>(`/api/tasks?${params}`, { requiresAuth: true, signal })
}

export async function getTaskCounts(filters: TaskFilters, signal: AbortSignal) {
  const query = queryString(filters).toString()
  const { status_counts } = await apiClient.apiGet<{ status_counts: TaskCounts }>(
    `/api/tasks/summary${query ? "?" + query : ""}`, { requiresAuth: true, signal }
  )
  return status_counts
}

export const getTask = (id: string, signal: AbortSignal) =>
  apiClient.apiGet<TaskDetail>(`/api/tasks/${encodeURIComponent(id)}`, { requiresAuth: true, signal })

export const updateTask = (id: string, action: "cancel" | "retry", signal: AbortSignal) =>
  apiClient.apiPost<TaskDetail>(`/api/tasks/${encodeURIComponent(id)}/${action}`, undefined, { requiresAuth: true, signal })
