import { apiClient } from "@/api/client";

interface MentionSession {
  thread_id: string;
  title: string | null;
  updated_at: string | null;
}

export function searchMentionSessions(query: string, signal: AbortSignal) {
  const params = new URLSearchParams({ query });
  return apiClient.apiGet<MentionSession[]>(`/api/mention/sessions?${params}`, {
    requiresAuth: true,
    cache: "no-store",
    signal,
  });
}

export function listMentionMcps(
  agentId: string,
  threadId: string | undefined,
  signal: AbortSignal,
) {
  const params = new URLSearchParams({ agent_id: agentId });
  if (threadId) params.set("thread_id", threadId);
  return apiClient.apiGet<string[]>(`/api/mention/mcps?${params}`, {
    requiresAuth: true,
    cache: "no-store",
    signal,
  });
}
