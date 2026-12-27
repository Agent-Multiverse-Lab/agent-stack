import { apiClient } from "@/api/client"

export interface SkillSummary {
  slug: string
  name: string
  description: string
  visibility: "private" | "shared"
  enabled: boolean
  agent_slugs: string[]
  revision: string
  can_manage: boolean
  version: string | null
  content_hash: string | null
  source_type: string
  updated_at: string
}

export interface SkillDetail extends SkillSummary {
  content: string
  files: string[]
  allowed_uids: string[] | null
}

export interface SkillDraft {
  id: string
  slug: string
  description: string
  version: string | null
  content: string
  files: string[]
  expires_at: string
  content_hash: string
}

export type SkillOptions = Pick<SkillDetail, "agent_slugs" | "enabled" | "allowed_uids">

const base = "/api/skills"
const auth = { requiresAuth: true }
const resource = (slug: string) => `${base}/${encodeURIComponent(slug)}`

export const listSkills = (signal?: AbortSignal) =>
  apiClient.apiGet<SkillSummary[]>(base, { ...auth, signal })

export const listAccessibleSkills = (agentId: string, signal?: AbortSignal) =>
  apiClient.apiGet<Pick<SkillSummary, "slug" | "name" | "description" | "source_type">[]>(`${base}/accessible?agent_slug=${encodeURIComponent(agentId)}`, { ...auth, signal })

export const getSkill = (slug: string) =>
  apiClient.apiGet<SkillDetail>(`${resource(slug)}/content`, auth)

export async function readSkillFile(slug: string, path: string, signal: AbortSignal) {
  const response = await apiClient.apiFetch(`${resource(slug)}/file?path=${encodeURIComponent(path)}`, { ...auth, signal })
  const data = await response.arrayBuffer()
  try {
    const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(data)
    return text.includes("\0") ? null : text
  } catch {
    return null
  }
}

export function prepareSkill(file: File) {
  const form = new FormData()
  form.append("file", file)
  return apiClient.apiPost<SkillDraft, FormData>(`${base}/import/prepare`, form, auth)
}

export function confirmSkill(id: string, shared: boolean, options: SkillOptions) {
  const scope = shared ? base : `${base}/personal`
  return apiClient.apiPost<SkillDetail, SkillOptions>(
    `${scope}/install-drafts/${encodeURIComponent(id)}/confirm`, options, auth,
  )
}

export async function updateSkill(
  item: Pick<SkillSummary, "slug" | "revision">,
  changes: Partial<SkillOptions> & { content?: string; files?: Record<string, string> },
): Promise<SkillDetail> {
  const response = await apiClient.apiFetch(resource(item.slug), {
    ...auth,
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...changes, expected_revision: item.revision }),
  })
  return response.json()
}

export const removeSkill = (item: Pick<SkillSummary, "slug" | "revision">) =>
  apiClient.apiDelete(`${resource(item.slug)}?expected_revision=${encodeURIComponent(item.revision)}`, auth)

export async function exportSkill(slug: string) {
  const response = await apiClient.apiFetch(`${resource(slug)}/export`, auth)
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement("a")
  link.href = url
  link.download = `${slug}.zip`
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
