import { apiClient } from "@/api/client"

const path = "/api/api-apps"
const auth = { requiresAuth: true }

export type AppKey = {
  id: string
  name: string
  suffix: string
  created_at: string
  expires_at: string | null
  revoked_at: string | null
  valid: boolean
}

export type AppEndUser = {
  id: number
  external_id: string
  enabled: boolean
  created_at: string
  input_count: number
}

export type ApiApp = {
  id: string
  name: string
  agent_id: string
  model_spec: string
  enabled: boolean
  keys: AppKey[]
  users: AppEndUser[]
  input_count: number
}

export type NewApp = Pick<ApiApp, "name" | "agent_id" | "model_spec">
type NewKey = { name: string; days: number | null }
type IssuedKey = { id: string; secret: string }

async function patch(url: string, body: object) {
  await apiClient.apiFetch(url, {
    ...auth,
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  })
}

export const apiApps = {
  list: (signal: AbortSignal) => apiClient.apiGet<ApiApp[]>(path, { ...auth, signal, cache: "no-store" }),
  create: (body: NewApp) => apiClient.apiPost<{ id: string }, NewApp>(path, body, auth),
  update: (id: string, body: { name: string } | { enabled: boolean }) => patch(path + "/" + id, body),
  register: (id: string, external_id: string) =>
    apiClient.apiPost<void, { external_id: string }>(path + "/" + id + "/users", { external_id }, auth),
  setUser: (id: string, user: number, enabled: boolean) => patch(path + "/" + id + "/users/" + user, { enabled }),
  issue: (id: string, body: NewKey) => apiClient.apiPost<IssuedKey, NewKey>(path + "/" + id + "/keys", body, auth),
  rotate: (id: string, key: string) => apiClient.apiPost<IssuedKey>(path + "/" + id + "/keys/" + key + "/rotate", undefined, auth),
  revoke: (id: string, key: string) => apiClient.apiDelete(path + "/" + id + "/keys/" + key, auth),
}
