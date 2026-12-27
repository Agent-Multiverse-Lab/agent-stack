import { ApiError, apiClient } from "@/api/client"

export interface ShareScope {
  access_level: "global" | "user" | "department"
  user_uids?: string[]
  department_ids?: number[]
}

export interface ShareConfig {
  version: 2
  read_scope: ShareScope
  manage_scope: ShareScope | null
}

export interface CatalogInput {
  name: string
  description: string
  kb_type?: string
  embedding_model_spec?: string
  additional_params?: Record<string, string>
  share_config?: ShareConfig | null
}

export interface CatalogBase {
  kb_id: string
  name: string
  description: string
  created_by: string
  kb_type: string
  supports_documents: boolean
  supports_document_read: boolean
  // 成员目录只返回以上摘要字段。
  created_at?: string
  can_manage?: boolean
  share_config?: ShareConfig | null
  embedding_model_spec?: string | null
  stats?: {
    file_count: number
    chunk_count: number
    total_size: number
    pending_parse_count: number
    pending_index_count: number
    processing_count: number
  }
}

export type CatalogTypes = Record<string, {
  name?: string
  create_params?: {
    options: Array<{ key: string; label: string; type: string; required: boolean; description?: string }>
  }
}>

const root = "/api/knowledge/knowledge-bases"
const auth = { requiresAuth: true }
export const catalogPath = (kbId: string) => `${root}/${encodeURIComponent(kbId)}`

export async function loadKnowledgeCatalog() {
  type Response = { knowledge_bases: CatalogBase[] }
  try {
    const result = await apiClient.apiGet<Response>(root, auth)
    return { admin: true, bases: result.knowledge_bases }
  } catch (error) {
    // 知识域角色独立于登录账号的系统角色。仅明确拒绝管理接口时降级。
    if (!(error instanceof ApiError) || error.status !== 403) throw error
    const result = await apiClient.apiGet<Response>(root + "/accessible", auth)
    return { admin: false, bases: result.knowledge_bases }
  }
}

export async function loadCatalogTypes() {
  const result = await apiClient.apiGet<{ kb_types: CatalogTypes }>("/api/knowledge/types", auth)
  return result.kb_types
}

export async function generateCatalogDescription(name: string, description: string, signal: AbortSignal) {
  const body = { name, current_description: description }
  const result = await apiClient.apiPost<{ status?: unknown; description?: unknown }, typeof body>(
    "/api/knowledge/generate-description", body, { ...auth, signal }
  )
  if (result?.status !== "success" || typeof result.description !== "string") return null
  const text = result.description.trim()
  return text && text.length <= 10000 && !text.includes("\0") ? text : null
}

export async function saveCatalogBase(payload: CatalogInput, kbId?: string): Promise<void> {
  if (kbId === undefined) {
    await apiClient.apiPost(root, payload, auth)
    return
  }
  await apiClient.apiFetch(catalogPath(kbId), {
    ...auth, method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
  })
}

export function deleteCatalogBase(kbId: string) {
  return apiClient.apiDelete(catalogPath(kbId), auth)
}
