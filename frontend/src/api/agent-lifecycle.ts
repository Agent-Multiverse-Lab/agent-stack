import { apiClient } from "@/api/client"
import type { Agent } from "@/types/agent"

export type AgentBackend = "LeaderAgent" | "SubAgentGraph"

export type CreateAgentRequest = {
  slug: string
  name: string
  description: string
  enabled: boolean
} & (
  | { backend_id: AgentBackend; internal_only: boolean; source_id?: never }
  | { source_id: string; backend_id?: never; internal_only?: never }
)

export function createSharedAgent(request: CreateAgentRequest) {
  return apiClient.apiPost<Agent, CreateAgentRequest>("/api/agent", request, { requiresAuth: true })
}
