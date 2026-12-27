import { apiClient } from "@/api/client"

export interface UserMemory {
  enable_memory: boolean
  content: string
  revision: number
}

export type MemoryChange = { enable_memory: boolean } | { content: string }
type MemoryUpdate = { revision: number } & MemoryChange
const endpoint = "/api/auth/me/memory"

export const getMemory = (expectedAccessToken: string, signal: AbortSignal) =>
  apiClient.apiGet<UserMemory>(endpoint, { requiresAuth: true, expectedAccessToken, signal })

export const updateMemory = (expectedAccessToken: string, payload: MemoryUpdate) =>
  apiClient.apiPost<UserMemory, MemoryUpdate>(endpoint, payload, { requiresAuth: true, expectedAccessToken })
