import { apiClient } from "@/api/client"

export const WORKSPACE_ROOT = "/home/user/workspace"

function workspaceParams(threadId: string, path?: string) {
  const params = new URLSearchParams()
  if (threadId) params.set("thread_id", threadId)
  if (path) params.set("path", path)
  return params
}

export const createWorkspaceDirectory = (path: string) =>
  apiClient.apiPost<{ path: string }, { path: string }>(
    "/api/workspace/directory", { path }, { requiresAuth: true },
  )

export interface WorkspaceResponse {
  thread_id: string | null
  root: string
  path: string
  entries: Array<{
    name: string
    path: string
    kind: "directory" | "file"
    size: number | null
    modified_at: string
    file_type?: "code" | "data" | "document" | "image" | null
  }>
}

export interface WorkspaceFileContentResponse {
  thread_id: string | null
  path: string
  content: string
  encoding: string
  truncated: boolean
}

/**
 * 列出指定会话工作区目录中的文件与子目录。
 * @param threadId 会话 ID，个人空间留空。
 * @param path 目标目录路径，默认由服务端按访问范围确定。
 * @returns 工作区状态及目录条目列表。
 */
export const listWorkspace = (threadId: string, path?: string) => {
  const params = workspaceParams(threadId, path)
  return apiClient.apiGet<WorkspaceResponse>(
    `/api/workspace/tree?${params.toString()}`,
    { requiresAuth: true }
  )
}

/**
 * 读取工作区中的指定文件内容。
 * @param threadId 会话 ID，个人空间留空。
 * @param path 文件路径。
 * @param editable 是否以可编辑模式读取，默认为 false。
 * @returns 文件文本内容、编码及是否截断标记。
 */
export const readWorkspaceFile = (threadId: string, path: string, editable = false) => {
  const params = workspaceParams(threadId, path)
  if (editable) params.set("editable", "true")
  return apiClient.apiGet<WorkspaceFileContentResponse>(
    `/api/workspace/file?${params.toString()}`,
    { requiresAuth: true }
  )
}

/**
 * 下载工作区中的指定文件。
 * @param threadId 会话 ID，个人空间留空。
 * @param path 文件路径。
 * @returns 文件二进制 Blob 对象。
 */
export const downloadWorkspaceFile = async (threadId: string, path: string): Promise<Blob> => {
  const params = workspaceParams(threadId, path)
  const response = await apiClient.apiFetch(
    `/api/workspace/download?${params.toString()}`,
    { method: "GET", requiresAuth: true, cache: "no-store" },
  )
  return response.blob()
}

/**
 * 重命名工作区中的文件或目录。
 * @param threadId 会话 ID，个人空间留空。
 * @param path 原文件或目录路径。
 * @param name 新的名称。
 * @returns 重命名后的目标路径。
 */
export const renameWorkspaceFile = (threadId: string, path: string, name: string) =>
  apiClient.apiPost<{ path: string }, { thread_id?: string; path: string; name: string }>(
    "/api/workspace/rename",
    { thread_id: threadId || undefined, path, name },
    { requiresAuth: true },
  )

/**
 * 更新工作区中的指定文件内容（带乐观并发校验）。
 * @param threadId 会话 ID，个人空间留空。
 * @param path 目标文件路径。
 * @param content 新的文件内容。
 * @param previousContent 修改前的原始内容，用于冲突检测。
 */
export const updateWorkspaceFile = async (
  threadId: string, path: string, content: string, previousContent: string,
) => {
  await apiClient.apiFetch("/api/workspace/file", {
    method: "PUT",
    requiresAuth: true,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ thread_id: threadId || undefined, path, content, previous_content: previousContent }),
  })
}

/**
 * 删除工作区中的指定文件或目录。
 * @param threadId 会话 ID，个人空间留空。
 * @param path 目标文件或目录路径。
 * @returns 删除完成后的空响应。
 */
export const deleteWorkspaceFile = (threadId: string, path: string) => {
  const params = workspaceParams(threadId, path)
  return apiClient.apiDelete(`/api/workspace/file?${params.toString()}`, { requiresAuth: true })
}

/**
 * 上传本地文件到工作区目录。
 * @param threadId 会话 ID，个人空间留空。
 * @param path 目标目录路径。
 * @param file 待上传的本地文件。
 * @returns 上传后新建的工作区文件条目信息。
 */
export const uploadWorkspaceFile = (
  threadId: string,
  path: string,
  file: File,
) => {
  const form = new FormData()
  if (threadId) form.append("thread_id", threadId)
  form.append("path", path)
  form.append("file", file)
  return apiClient.apiPost<WorkspaceResponse["entries"][number], FormData>(
    "/api/workspace/upload",
    form,
    { requiresAuth: true },
  )
}
