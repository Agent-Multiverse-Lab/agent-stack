import { ApiError, apiClient } from "@/api/client"
import { getAccessToken } from "@/api/session"

export type McpAuth = "none" | "bearer" | "api_key" | "oauth"
export type McpTransport = "streamable_http" | "sse"
export type McpEndpoints = Record<string, (McpTransport | "oauth")[]>

interface McpSettings {
  slug: string
  name: string
  description: string
  url: string
  transport: McpTransport
  auth_mode: McpAuth
  api_key_header: string | null
  variables: Record<string, string>
}

export interface PersonalMcp extends McpSettings {
  revision: string
  credential_set: boolean
  enabled: boolean
  status: "untested" | "connected" | "failed" | "reconnect_required"
  checked_at: string | null
  tools: string[]
}

export interface McpWrite extends McpSettings {
  revision?: string
  values: Record<string, string>
  credential?: string
}

export interface PersonalCatalog {
  endpoints: McpEndpoints
  servers: PersonalMcp[]
}

export type McpControl = "enable" | "disable" | "disconnect"
const base = "/api/mcp/personal"
const attemptKey = "am.personal-mcp.oauth"
const path = (slug: string) => base + "/" + encodeURIComponent(slug)

export function createPersonalMcpApi() {
  const options = { requiresAuth: true, expectedAccessToken: getAccessToken() ?? "", cache: "no-store" as const }

  return {
    list: (signal: AbortSignal) => apiClient.apiGet<PersonalCatalog>(base, { ...options, signal }),

    async save(data: McpWrite): Promise<PersonalMcp> {
      if (!data.revision) return apiClient.apiPost<PersonalMcp, McpWrite>(base, data, options)
      const result = await apiClient.apiFetch(path(data.slug), {
        ...options, method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
      })
      return result.json()
    },

    check: ({ slug, revision }: PersonalMcp) =>
      apiClient.apiPost<PersonalMcp, { revision: string }>(path(slug) + "/check", { revision }, options),

    control: ({ slug, revision }: PersonalMcp, action: McpControl) =>
      apiClient.apiPost<PersonalMcp, { revision: string; action: McpControl }>(
        path(slug) + "/control", { revision, action }, options,
      ),

    remove: ({ slug, revision }: PersonalMcp) =>
      apiClient.apiDelete(path(slug) + "?revision=" + encodeURIComponent(revision), options),

    async authorize({ slug, revision }: PersonalMcp) {
      const result = await apiClient.apiPost<{ authorization_url: string; revision: string }, { revision: string }>(
        path(slug) + "/authorize", { revision }, options,
      )
      const url = new URL(result.authorization_url)
      const state = url.searchParams.get("state")
      if (url.protocol !== "https:" || !state) throw new Error()
      sessionStorage.setItem(attemptKey, JSON.stringify({ slug, state, revision: result.revision }))
      window.location.assign(url.href)
    },

    async complete(query: URLSearchParams) {
      const stored = sessionStorage.getItem(attemptKey)
      sessionStorage.removeItem(attemptKey)
      const code = query.get("code")
      const state = query.get("state")
      const attempt = stored ? JSON.parse(stored) : null
      if (query.has("error") || !code || !state || attempt?.state !== state ||
          !/^[a-z][a-z0-9-]{0,19}$/.test(attempt.slug)) throw new Error()
      return apiClient.apiPost<PersonalMcp, { revision: string; state: string; code: string }>(
        path(attempt.slug) + "/complete", { revision: attempt.revision, state, code }, options,
      )
    },
  }
}

export type PersonalMcpApi = ReturnType<typeof createPersonalMcpApi>

// 仅显示本地固定文案，避免代理或远端的错误体中夹带凭据。
export function mcpError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 409 && !error.data) return "Your session changed. Reload before trying again."
    if (error.status === 409) return "Service changed or ID already used. Refresh and try again."
    if (error.status === 422) return "Check the server ID, endpoint, authentication and variables."
    if (error.status === 503) return "Check the server credential encryption key."
  }
  return "Could not update the connection. Please retry."
}
