import { apiClient } from "@/api/client"

export type OcrEngine = { id: string; name: string; extensions: string[] }
export type OcrStatus = "healthy" | "configured" | "unhealthy" | "unavailable"

const root = "/api/knowledge/ocr"

export async function loadOcrOptions(signal: AbortSignal): Promise<OcrEngine[]> {
  const options = await apiClient.apiGet<Record<string, { name: string; extensions: string[] }>>(
    root + "/options", { requiresAuth: true, signal }
  )
  return Object.entries(options).flatMap(([id, option]) => {
    if (!/^[a-z][a-z0-9_]*$/.test(id) || id === "disable" ||
      typeof option?.name !== "string" || !option.name.trim() || !Array.isArray(option.extensions)) return []
    const extensions = option.extensions
      .filter(ext => typeof ext === "string" && /^\.[a-z0-9]+$/i.test(ext))
      .map(ext => ext.toLowerCase())
    return extensions.length ? [{ id, name: option.name, extensions }] : []
  })
}

export async function checkOcrHealth(signal: AbortSignal): Promise<Map<string, OcrStatus>> {
  const data = await apiClient.apiGet<Record<string, unknown>>(
    root + "/health", { requiresAuth: true, signal, cache: "no-store" }
  )
  const statuses = new Map<string, OcrStatus>()
  for (const [id, status] of Object.entries(data)) {
    if (status === "healthy" || status === "configured" || status === "unhealthy" || status === "unavailable") {
      statuses.set(id, status)
    }
  }
  return statuses
}
