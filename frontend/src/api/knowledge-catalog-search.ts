import { apiClient } from "@/api/client"
import { catalogPath, type CatalogBase } from "@/api/knowledge-catalog"

export type CatalogSearchMode = "filename" | "content"

interface SourceLocation {
  revision?: number
  generation?: string | null
  start_line?: number | null
}

export interface CatalogHit extends SourceLocation {
  file_id?: string
  filename: string
  content?: string
  status?: string
}

interface QueryHit {
  content: string
  file_id?: string
  file_name?: string
  metadata?: SourceLocation & { source?: string; file_id?: string }
}

interface SourceWindow {
  content: string
  next_offset: number | null
}

export async function searchCatalogBase(base: CatalogBase, mode: CatalogSearchMode, query: string, signal: AbortSignal, offset = 0) {
  const path = catalogPath(base.kb_id)
  const options = { requiresAuth: true, signal }
  if (mode === "filename") {
    const params = new URLSearchParams({ query, offset: String(offset), limit: "25" })
    return apiClient.apiGet<{ files: CatalogHit[]; has_more: boolean }>(
      `${path}/documents/search?${params}`, options
    )
  }
  const payload = { query, meta: {} }
  const { result } = await apiClient.apiPost<{ result: QueryHit[] }, typeof payload>(`${path}/query`, payload, options)
  return {
    files: result.map(({ content, file_id, file_name, metadata }): CatalogHit => ({
      file_id: file_id ?? metadata?.file_id,
      filename: file_name || metadata?.source || file_id || base.name,
      content,
      revision: metadata?.revision,
      generation: metadata?.generation,
      start_line: metadata?.start_line
    })),
    has_more: false
  }
}

export function readCatalogSource(kbId: string, hit: CatalogHit, offset: number, signal: AbortSignal) {
  if (!hit.file_id) return Promise.reject(new Error("Missing source file ID"))
  const params = new URLSearchParams({ offset: String(offset) })
  if (hit.revision != null) params.set("revision", String(hit.revision))
  if (hit.generation) params.set("generation", hit.generation)
  return apiClient.apiGet<SourceWindow>(
    `${catalogPath(kbId)}/documents/${encodeURIComponent(hit.file_id)}/open?${params}`,
    { requiresAuth: true, signal }
  )
}
