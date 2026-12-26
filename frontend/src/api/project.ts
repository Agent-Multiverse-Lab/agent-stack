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

/**
 * 创建一个新项目。
 * @param name 项目名称。
 * @param path 已有目录，空字符串自动创建，省略时兼容旧会话分组。
 * @param key 重试同一次创建时复用的请求标识。
 * @returns 新创建的项目详情。
 */
export function createProject(name: string, path?: string, key?: string) {
  const body = { name, managed: path === "", workdir_path: path || undefined }
  return apiClient.apiPost<ProjectResponse, typeof body>("/api/projects", body, {
    requiresAuth: true,
    headers: key ? { "Idempotency-Key": key } : undefined,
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
 * 删除项目时保留文件。绑定目录的会话归档，旧分组的会话解除归属。
 * @param projectId 项目的对外 UUID。
 * @returns 删除完成后的空响应。
 */
export const deleteProject = (projectId: string) =>
  apiClient.apiDelete(`/api/projects/${encodeURIComponent(projectId)}`, { requiresAuth: true })
