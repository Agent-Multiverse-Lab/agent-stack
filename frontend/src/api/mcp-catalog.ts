import { apiClient } from "@/api/client"

export interface McpCatalogServer {
  name: string
  transport: "streamable_http" | "sse" | "websocket" | null
  discovery_failed: boolean
  tools: string[]
  agents: { id: string; name: string; enabled: boolean; all_servers: boolean }[]
}

export interface McpCatalogSnapshot {
  discovered_at: string | null
  servers: McpCatalogServer[]
}

export const getMcpCatalog = (signal: AbortSignal) =>
  apiClient.apiGet<McpCatalogSnapshot>("/api/agent/settings/mcp/catalog", {
    requiresAuth: true,
    signal,
    cache: "no-store",
  })
