import { apiClient } from "@/api/client"
import { saveKnowledgeDownload } from "@/api/knowledge"
import { catalogPath } from "@/api/knowledge-catalog"

const auth = { requiresAuth: true }
const documents = (id: string) => catalogPath(id) + "/documents"
const documentPath = (id: string, fileId: string) => documents(id) + "/" + encodeURIComponent(fileId)

export interface CatalogDocument {
  file_id: string
  filename: string
  status: string
}

export interface CatalogDocuments {
  files: CatalogDocument[]
  total: number
  has_more: boolean
}

export function listCatalogDocuments(id: string, page: number) {
  return apiClient.apiGet<CatalogDocuments>(documents(id) + "?recursive=true&page=" + page + "&page_size=20", auth)
}

export function processCatalogDocuments(id: string, action: "parse-pending" | "index-pending") {
  return apiClient.apiPost(documents(id) + "/" + action, undefined, auth)
}

export function deleteCatalogDocument(id: string, fileId: string) {
  return apiClient.apiDelete(documentPath(id, fileId), auth)
}

export async function downloadCatalogDocument(id: string, file: CatalogDocument) {
  const response = await apiClient.apiFetch(documentPath(id, file.file_id) + "/download", auth)
  saveKnowledgeDownload(await response.blob(), file.filename)
}
