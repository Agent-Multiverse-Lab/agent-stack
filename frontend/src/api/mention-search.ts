import { apiClient } from "@/api/client"

export interface MentionFile {
  path: string
  name: string
  is_dir: boolean
}

/** 搜索当前用户的工作区。新对话在首条消息发送前还没有会话 ID。 */
export function searchMentionFiles(query: string, threadId?: string, signal?: AbortSignal, projectId?: string) {
  const params = new URLSearchParams({ query })
  if (threadId) params.set("thread_id", threadId)
  else if (projectId) params.set("project_id", projectId)
  return apiClient.apiGet<MentionFile[]>(`/api/mention/search?${params}`, {
    requiresAuth: true,
    cache: "no-store",
    signal,
  })
}
