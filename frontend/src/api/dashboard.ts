import { apiClient } from "@/api/client";

export interface DailyUsage {
  date: string;
  active_users: number;
  new_sessions: number;
  model_calls: number;
  reported_calls: number;
  total_tokens: number;
  tool_calls: number;
}

export interface ToolStats {
  total_calls: number;
  successful_calls: number;
  failed_calls: number;
  top: { name: string; calls: number; successful_calls: number; failed_calls: number }[];
}

export interface UsageStats {
  total_users: number;
  new_users: number;
  active_users: number;
  total_sessions: number;
  new_sessions: number;
  messages: number;
  model_calls: number;
  reported_calls: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  daily: DailyUsage[];
  tools: ToolStats;
}

export interface KnowledgeStats {
  total_knowledge_bases: number;
  total_files: number;
  total_storage_size: number;
  total_chunks: number;
  new_knowledge_bases: number;
  new_files: number;
  file_type_distribution: Record<string, number>;
  knowledge_bases_by_type: Record<string, number>;
}

export interface DashboardStats {
  start_date: string;
  end_date: string;
  usage: UsageStats;
  agents: { name: string | null; sessions: number }[];
  knowledge: KnowledgeStats;
}

export function getDashboardStats(days: number, signal: AbortSignal) {
  return apiClient.apiGet<DashboardStats>(`/api/dashboard/stats?days=${days}`, { requiresAuth: true, signal });
}
