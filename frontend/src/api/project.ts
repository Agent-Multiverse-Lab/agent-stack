import { apiClient } from "@/api/client"

export interface ProjectResponse {
  project_id: string
  workdir_path?: string | null
  name: string
  pinned: boolean
  pinned_at: string | null
  created_at: string
  updated_at: string
}

/**
 * 获取当前用户的项目列表。
 * @returns 项目列表。
 */
export const listProjects = () =>
  apiClient.apiGet<ProjectResponse[]>("/api/projects", { requiresAuth: true })

export interface ProjectHistoryItem {
  thread_id: string
  title: string
  agent_id: string
  workdir_path: string
  updated_at: string
}

/** 按工作目录分页检索当前用户的历史对话。 */
export function listProjectHistory(query: string, offset: number) {
  const params = new URLSearchParams({ query, offset: String(offset) })
  return apiClient.apiGet<{ items: ProjectHistoryItem[]; has_more: boolean }>(
    `/api/projects/history-candidates?${params}`, { requiresAuth: true },
  )
}

/**
 * 创建一个新项目。
 * @param name 项目名称。
 * @param path 要关联的工作区相对目录。
 * @param key 重试同一次创建时复用的请求标识。
 * @returns 新创建的项目详情。
 */
export function createProject(name: string, path: string, key: string) {
  const body = { name, workdir_path: path }
  return apiClient.apiPost<ProjectResponse, typeof body>("/api/projects", body, {
    requiresAuth: true,
    headers: { "Idempotency-Key": key },
  })
}

/**
 * 更新项目名称或置顶状态。
 * @param projectId 项目的对外 UUID。
 * @param fields 需要更新的项目字段。
 * @returns 更新后的项目详情。
 */
export const updateProject = async (projectId: string, fields: { name?: string; pinned?: boolean }): Promise<ProjectResponse> => {
  const response = await apiClient.apiFetch(`/api/projects/${encodeURIComponent(projectId)}`, {
    method: "PUT", requiresAuth: true,
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(fields),
  })
  return response.json()
}

/**
 * 删除项目时归档其会话，保留所有文件。
 * @param projectId 项目的对外 UUID。
 * @returns 删除完成后的空响应。
 */
export const deleteProject = (projectId: string) =>
  apiClient.apiDelete(`/api/projects/${encodeURIComponent(projectId)}`, { requiresAuth: true })
