import { apiClient } from "@/api/client"
import type { Agent, AgentContext, AgentSummary } from "@/types/agent"

export interface McpBinding {
  id: string
  name: string
  mcps: string[]
}

export interface McpSettings {
  servers: string[]
  agents: McpBinding[]
}

export const getMcpSettings = (signal: AbortSignal) =>
  apiClient.apiGet<McpSettings>("/api/agent/settings/mcp", { requiresAuth: true, signal, cache: "no-store" })

export async function saveMcpBinding(agentId: string, servers: string[] | null): Promise<string[]> {
  const response = await apiClient.apiFetch(`/api/agent/${encodeURIComponent(agentId)}/mcp`, {
    requiresAuth: true,
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ servers }),
  })
  return response.json()
}

export async function saveAgentModel(agentId: string, expected: string | null, modelSpec: string | null) {
  await apiClient.apiFetch(`/api/agent/${encodeURIComponent(agentId)}/model`, {
    requiresAuth: true,
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_model_spec: expected, model_spec: modelSpec }),
  })
}

export async function saveAgentSummary(agentId: string, expected: AgentSummary, summary: AgentSummary) {
  await apiClient.apiFetch(`/api/agent/${encodeURIComponent(agentId)}/summary`, {
    requiresAuth: true,
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected, summary }),
  })
}

export async function saveAgentPrompt(agentId: string, expected: string, prompt: string) {
  await apiClient.apiFetch(`/api/agent/${encodeURIComponent(agentId)}/prompt`, {
    requiresAuth: true,
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_system_prompt: expected, system_prompt: prompt }),
  })
}

export interface AgentUpdateRequest {
  name?: string
  description?: string
  enabled?: boolean
}

/**
 * 获取当前可用的 Agent 列表。
 * @param signal 可选的中断信号，用于取消请求。
 * @returns Agent 配置列表。
 */
export const listAgents = (signal?: AbortSignal) =>
  apiClient.apiGet<Agent[]>("/api/agent", {
    requiresAuth: true,
    signal,
  })

/**
 * 获取指定 Agent 的上下文详情。
 * @param agentId Agent 唯一标识。
 * @param signal 可选的中断信号，用于取消请求。
 * @returns Agent 的上下文配置与提示词等信息。
 */
export const getAgentContext = (agentId: string, signal?: AbortSignal) =>
  apiClient.apiGet<AgentContext>(
    `/api/agent/${encodeURIComponent(agentId)}`,
    {
      requiresAuth: true,
      signal,
    }
  )

/**
 * 更新指定 Agent 的名称、描述或启用状态。
 * @param agentId Agent 唯一标识。
 * @param request 需要修改的 Agent 字段。
 * @returns 更新后的 Agent 信息。
 */
export const updateAgent = async (
  agentId: string,
  request: AgentUpdateRequest
): Promise<Agent> => {
  const response = await apiClient.apiFetch(
    `/api/agent/${encodeURIComponent(agentId)}`,
    {
      method: "PUT",
      requiresAuth: true,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    }
  )
  return response.json()
}
