import { apiClient } from "@/api/client"

const base = "/api/scheduled-tasks"
const path = (id: string) => `${base}/${encodeURIComponent(id)}`

export interface ScheduleCreate {
  name: string | null
  thread_id: string
  query: string
  model_spec: string | null
  start_at: string
  interval_minutes: number | null
}

export type ScheduleUpdate = Partial<Omit<ScheduleCreate, "thread_id"> & { enabled: boolean }>

export interface Schedule extends Omit<ScheduleCreate, "start_at"> {
  schedule_id: string
  agent_id: string
  enabled: boolean
  next_fire_at: string | null
  last_fire_at: string | null
  last_request_id: string | null
  last_error: string | null
  created_at: string
  session_available: boolean
  thread_title: string | null
}

export interface ScheduleOccurrence {
  occurrence_id: string
  scheduled_for: string
  trigger: "scheduled" | "manual"
  status: "dispatching" | "submitted" | "skipped" | "cancelled" | "failed"
  error: string | null
  request_id: string | null
  request_status: string | null
  turn_id: string | null
  turn_status: string | null
  run_id: string | null
  session_available: boolean
  created_at: string
  updated_at: string
}

// 筛选和计数覆盖全部计划。刷新时按 ID 合并翻页期间插入新计划导致的重复项。
export async function listSchedules(signal?: AbortSignal): Promise<Schedule[]> {
  const items = new Map<string, Schedule>()
  for (let offset = 0; ; offset += 100) {
    const rows = await apiClient.apiGet<Schedule[]>(`${base}?limit=100&offset=${offset}`, {
      requiresAuth: true, signal, cache: "no-store",
    })
    for (const row of rows) items.set(row.schedule_id, row)
    if (rows.length < 100) return [...items.values()]
  }
}

export const listOccurrences = (id: string, limit: number, offset: number, signal?: AbortSignal) =>
  apiClient.apiGet<ScheduleOccurrence[]>(`${path(id)}/occurrences?limit=${limit}&offset=${offset}`, {
    requiresAuth: true, signal, cache: "no-store",
  })

export const createSchedule = (payload: ScheduleCreate, requestId: string) =>
  apiClient.apiPost<Schedule, ScheduleCreate>(base, payload, {
    requiresAuth: true, headers: { "Idempotency-Key": requestId },
  })

export async function updateSchedule(id: string, payload: ScheduleUpdate): Promise<Schedule> {
  const response = await apiClient.apiFetch(path(id), {
    method: "PATCH", requiresAuth: true, headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  })
  return response.json()
}

export const deleteSchedule = (id: string) =>
  apiClient.apiDelete(path(id), { requiresAuth: true })

export const runSchedule = (id: string, requestId: string) =>
  apiClient.apiPost<ScheduleOccurrence>(`${path(id)}/run-now`, undefined, {
    requiresAuth: true, headers: { "Idempotency-Key": requestId },
  })
