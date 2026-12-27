import { apiClient } from "@/api/client"

export interface ToolCatalogItem {
  slug: string
  name: string
  description: string
  category: string
  tags: string[]
  config_guide: string
  args: {
    name: string
    type: string
    description: string
    required: boolean
  }[]
}

export async function listTools(signal: AbortSignal): Promise<ToolCatalogItem[]> {
  const response = await apiClient.apiGet<{ success: boolean, data: ToolCatalogItem[] }>(
    "/api/system/tools", { requiresAuth: true, signal, cache: "no-store" },
  )
  if (!response.success || !Array.isArray(response.data)) throw new Error("Invalid tool catalog")
  return response.data
}
