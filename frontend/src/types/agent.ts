export interface AgentContext {
  system_prompt: string
  provider_id: string
  model: string
  summary_threshold: number
  summary_keep_messages: number
  summary_prompt: string
  summary_tool_result_token_limit: number
  tools: unknown[]
  mcps: string[]
  skill_root: string | null
  skills: string[]
}

export type AgentSummary = Pick<AgentContext,
  "summary_threshold" | "summary_keep_messages" | "summary_tool_result_token_limit" | "summary_prompt"
>

export interface Agent {
  id: string
  name: string
  description: string
  internal_only: boolean
  enabled: boolean
  context?: AgentContext | null
}
