import { apiClient } from "@/api/client"

export interface UploadedAttachmentResponse {
  file_id: string
  file_name: string
  content_type: string
  file_size: number
  bucket_name: string
  object_name: string
  access_url: string
}

/** Resolve the current object after a draft is moved into a session. */
export async function downloadChatAttachment(fileId: string, signal?: AbortSignal) {
  const response = await apiClient.apiFetch(
    `/api/v1/agents/files/${encodeURIComponent(fileId)}/download`,
    { method: "GET", requiresAuth: true, cache: "no-store", signal },
  )
  return response.blob()
}

export interface ThreadMessageAttachmentResponse {
  file_id: string
  file_name: string
  content_type: string
  file_size: number
  available: boolean
  access_url: string | null
}

/**
 * 批量上传对话附件文件。
 * @param files 待上传的本地文件列表。
 * @returns 上传成功的附件元数据及访问地址列表。
 */
export const uploadChatAttachments = (files: File[]) => {
  const body = new FormData()
  files.forEach((file) => body.append("files", file, file.name))
  return apiClient.apiPost<UploadedAttachmentResponse[], FormData>(
    "/api/v1/agents/files",
    body,
    { requiresAuth: true }
  )
}
