import { apiClient } from "@/api/client"

export interface KnowledgeMcpKey {
  id: string
  name: string
  prefix: string
  created_at: string
  expires_at: string
}

export interface IssuedKnowledgeMcpKey extends KnowledgeMcpKey {
  token: string
}

const auth = { requiresAuth: true }
const path = (kbId: string) => `/api/knowledge/bases/${encodeURIComponent(kbId)}/mcp-keys`

export function listKnowledgeMcpKeys(kbId: string) {
  return apiClient.apiGet<KnowledgeMcpKey[]>(path(kbId), auth)
}

export function issueKnowledgeMcpKey(kbId: string, name: string, days: number) {
  const body = { name, ttl_days: days }
  return apiClient.apiPost<IssuedKnowledgeMcpKey, typeof body>(path(kbId), body, auth)
}

export function revokeKnowledgeMcpKey(kbId: string, id: string) {
  return apiClient.apiDelete(`${path(kbId)}/${encodeURIComponent(id)}`, auth)
}
