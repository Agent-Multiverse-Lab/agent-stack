import { apiClient } from "@/api/client"
import type { SkillDetail } from "@/api/skill"

export interface SkillVersion {
  version: string
  created_at: string
  content_hash: string
}

export interface SkillFileChange {
  path: string
  status: "added" | "removed" | "modified"
  diff: string | null
  binary: boolean
  truncated: boolean
}

type Revision = { expected_revision: string }
const auth = { requiresAuth: true, cache: "no-store" } as const
const versions = (item: SkillDetail) => `/api/skills/${encodeURIComponent(item.slug)}/versions`
const snapshot = (item: SkillDetail, version: string) => `${versions(item)}/${encodeURIComponent(version)}`

export const listSkillVersions = (item: SkillDetail) =>
  apiClient.apiGet<{ revision: string, versions: SkillVersion[] }>(versions(item), auth)

export const releaseSkillVersion = (item: SkillDetail) =>
  apiClient.apiPost<SkillVersion, Revision>(versions(item), { expected_revision: item.revision }, auth)

export const restoreSkillVersion = (item: SkillDetail, version: string) =>
  apiClient.apiPost<SkillDetail, Revision>(`${snapshot(item, version)}/restore`, { expected_revision: item.revision }, auth)

export const deleteSkillVersion = (item: SkillDetail, version: string) =>
  apiClient.apiDelete(`${snapshot(item, version)}?expected_revision=${encodeURIComponent(item.revision)}`, auth)

export function compareSkillVersion(item: SkillDetail, version: string, target: string) {
  const params = new URLSearchParams({ expected_revision: item.revision })
  if (target) params.set("target", target)
  return apiClient.apiGet<{ files: SkillFileChange[] }>(`${snapshot(item, version)}/compare?${params}`, auth)
}
