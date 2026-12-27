import { apiClient } from "@/api/client"

export type SkillToolReview = {
  action: "install_skill" | "mark_for_improvement"
  status: "pending" | "saved" | "confirmed"
  agent_slug: string
  slug?: string
  source?: string
  reason?: string
  content?: string
  files?: string[]
  expires_at?: string
}

const path = (id: string) => "/api/skills/tools/receipts/" + encodeURIComponent(id)

export function readSkillTool(id: string, signal: AbortSignal) {
  return apiClient.apiGet<SkillToolReview>(path(id), { requiresAuth: true, cache: "no-store", signal })
}

export function confirmSkillTool(id: string) {
  return apiClient.apiPost<SkillToolReview>(path(id) + "/confirm", undefined, { requiresAuth: true })
}
