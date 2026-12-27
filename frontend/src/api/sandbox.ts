import { apiClient } from "@/api/client"

export interface DockerCommand {
  command_id: string
  deadline: string
  cancel_requested: boolean
}

export interface DockerInstance {
  generation: string
  thread_id: string
  run_id: string
  status: "idle" | "running" | "releasing"
  commands?: DockerCommand[]
  command_id: string | null
  deadline: string | null
}

export const listDockerInstances = (signal: AbortSignal) =>
  apiClient.apiGet<DockerInstance[]>("/api/sandbox/runtime", { requiresAuth: true, signal })

export const cancelDockerCommand = (generation: string, commandId: string) =>
  apiClient.apiPost<{ status: "cancelling" }>(
    `/api/sandbox/runtime/${encodeURIComponent(generation)}/commands/${encodeURIComponent(commandId)}/cancel`,
    undefined, { requiresAuth: true },
  )

export const rebuildDockerInstance = (generation: string) =>
  apiClient.apiPost<{ status: "releasing" }>(
    `/api/sandbox/runtime/${encodeURIComponent(generation)}/rebuild`, undefined, { requiresAuth: true },
  )

export const WORKSPACE_ROOT = "/workspace"

export function createWorkspaceDirectory(path: string) {
  return apiClient.apiPost<{ path: string }, { path: string }>(
    "/api/sandbox/workspace/directories", { path }, { requiresAuth: true },
  )
}

export interface SandboxWorkspaceResponse {
  docker_runtime_enabled?: boolean
  thread_id: string
  sandbox_id: string
  status: string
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

export type WorkspaceCopySource = { path: string } | { file_id: string }

export function saveWorkspaceCopy(
  threadId: string,
  source: WorkspaceCopySource,
  destination: string,
  name: string,
) {
  const body = { ...source, thread_id: threadId, destination, name }
  return apiClient.apiPost<{ path: string }, typeof body>(
    "/api/sandbox/workspace/save-as", body, { requiresAuth: true },
  )
}

export interface SandboxFileContentResponse {
  thread_id: string
  sandbox_id: string
  path: string
  content: string
  encoding: string
  truncated: boolean
}

/**
 * 列出指定会话沙箱工作区目录中的文件与子目录。
 * @param threadId 会话 ID。
 * @param path 目标目录路径，默认为 /workspace。
 * @param signal 可选的请求中止信号。
 * @returns 沙箱工作区状态及目录条目列表。
 */
export const listSandboxWorkspace = (
  threadId: string,
  path = "/workspace",
  signal?: AbortSignal,
) => {
  const params = new URLSearchParams({ thread_id: threadId, path })
  return apiClient.apiGet<SandboxWorkspaceResponse>(
    `/api/sandbox/workspace?${params.toString()}`,
    { requiresAuth: true, ...(signal ? { signal } : {}) }
  )
}

/**
 * 读取沙箱工作区中的指定文件内容。
 * @param threadId 会话 ID。
 * @param path 文件路径。
 * @param editable 是否以可编辑模式读取，默认为 false。
 * @param signal 可选的请求中止信号。
 * @returns 文件文本内容、编码及是否截断标记。
 */
export const readSandboxFile = (
  threadId: string,
  path: string,
  editable = false,
  signal?: AbortSignal,
) => {
  const params = new URLSearchParams({ thread_id: threadId, path })
  if (editable) params.set("editable", "true")
  return apiClient.apiGet<SandboxFileContentResponse>(
    `/api/sandbox/workspace/content?${params.toString()}`,
    { requiresAuth: true, ...(signal ? { signal } : {}) }
  )
}

/**
 * 下载沙箱工作区中的指定文件。
 * @param threadId 会话 ID。
 * @param path 文件路径。
 * @param signal 可选的请求中止信号。
 * @returns 文件二进制 Blob 对象。
 */
export const downloadSandboxFile = async (
  threadId: string,
  path: string,
  signal?: AbortSignal,
): Promise<Blob> => {
  const params = new URLSearchParams({ thread_id: threadId, path })
  const response = await apiClient.apiFetch(
    `/api/sandbox/workspace/download?${params.toString()}`,
    { method: "GET", requiresAuth: true, cache: "no-store", ...(signal ? { signal } : {}) },
  )
  return response.blob()
}

/**
 * 重命名沙箱工作区中的文件。
 * @param threadId 会话 ID。
 * @param path 原文件路径。
 * @param name 新的名称。
 * @returns 重命名后的目标路径。
 */
export const renameSandboxFile = (threadId: string, path: string, name: string) =>
  apiClient.apiPost<{ path: string }, { thread_id: string; path: string; name: string }>(
    "/api/sandbox/workspace/rename",
    { thread_id: threadId, path, name },
    { requiresAuth: true },
  )

/**
 * 更新沙箱工作区中的指定文件内容（带乐观并发校验）。
 * @param threadId 会话 ID。
 * @param path 目标文件路径。
 * @param content 新的文件内容。
 * @param previousContent 修改前的原始内容，用于冲突检测。
 */
export const updateSandboxFile = async (
  threadId: string, path: string, content: string, previousContent: string,
) => {
  await apiClient.apiFetch("/api/sandbox/workspace/content", {
    method: "PUT",
    requiresAuth: true,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ thread_id: threadId, path, content, previous_content: previousContent }),
  })
}

/**
 * 删除沙箱工作区中的指定文件。
 * @param threadId 会话 ID。
 * @param path 目标文件路径。
 * @returns 删除完成后的空响应。
 */
export const deleteSandboxFile = (threadId: string, path: string) => {
  const params = new URLSearchParams({ thread_id: threadId, path })
  return apiClient.apiDelete(`/api/sandbox/workspace/file?${params.toString()}`, { requiresAuth: true })
}

/**
 * 上传本地文件到指定会话的沙箱工作区目录。
 * @param threadId 会话 ID。
 * @param path 目标目录路径。
 * @param file 待上传的本地文件。
 * @param relativePath 个人工作区内相对上传目录的路径，包含文件名。指定时仅新建，不覆盖。
 * @returns 上传后新建的工作区文件条目信息。
 */
export const uploadSandboxFile = (
  threadId: string,
  path: string,
  file: File,
  relativePath?: string,
) => {
  const form = new FormData()
  form.append("thread_id", threadId)
  form.append("path", path)
  if (relativePath !== undefined) {
    form.append("relative_path", relativePath)
    // Folder pickers may otherwise submit the entire relative path as the multipart filename.
    form.append("file", file, file.name)
  } else {
    form.append("file", file)
  }
  return apiClient.apiPost<SandboxWorkspaceResponse["entries"][number], FormData>(
    "/api/sandbox/workspace/upload",
    form,
    { requiresAuth: true },
  )
}

export function deleteWorkspaceDirectory(path: string) {
  const params = new URLSearchParams({ path })
  return apiClient.apiDelete(`/api/sandbox/workspace/directory?${params}`, { requiresAuth: true })
}
