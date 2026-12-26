import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react"
import type { ReactNode } from "react"

import { listModels } from "@/api/model"
import { useAuth } from "@/context/AuthContext"
import type { ChatModelOption } from "@/types/model"

export interface ModelState {
  models: ChatModelOption[]
  selectedModelId: string
  loading: boolean
  selectModel: (modelId: string) => void
  refreshModels: () => Promise<void>
}

const ModelContext = createContext<ModelState | null>(null)

export function ModelProvider({ children }: { children: ReactNode }) {
  const { accessToken } = useAuth()
  const [models, setModels] = useState<ChatModelOption[]>([])
  const [selectedModelId, setSelectedModelId] = useState("")
  const [loading, setLoading] = useState(false)
  const requestIdRef = useRef(0)

  const refreshModels = useCallback(async () => {
    const requestId = ++requestIdRef.current
    if (!accessToken) {
      setModels([])
      setSelectedModelId("")
      setLoading(false)
      return
    }
    setLoading(true)
    try {
      const catalog = await listModels("chat")
      if (requestIdRef.current !== requestId) return
      const flattened: ChatModelOption[] = Object.values(catalog).flatMap((entry) =>
        entry.models.map((model) => ({
          id: `${entry.provider_id}:${model.model_id}`,
          model_id: model.model_id,
          name: model.model_id,
          provider: entry.provider_id,
          provider_name: entry.display_name,
          capabilities: model.capabilities,
          is_available: true,
        }))
      )
      setModels(flattened)
      setSelectedModelId((current) =>
        current && flattened.some((model) => model.id === current && model.is_available)
          ? current
          : (flattened[0]?.id ?? "")
      )
    } catch {
      if (requestIdRef.current !== requestId) return
      setModels([])
      setSelectedModelId("")
    } finally {
      if (requestIdRef.current === requestId) setLoading(false)
    }
  }, [accessToken])

  useEffect(() => {
    const requestId = requestIdRef
    if (!accessToken) {
      requestId.current += 1
      setModels([])
      setSelectedModelId("")
      setLoading(false)
      return
    }
    setModels([])
    setSelectedModelId("")
    void refreshModels()
    return () => {
      requestId.current += 1
    }
  }, [accessToken, refreshModels])

  const selectModel = useCallback((modelId: string) => {
    if (models.some((model) => model.id === modelId && model.is_available)) {
      setSelectedModelId(modelId)
    }
  }, [models])

  const value = useMemo(
    () => ({ models, selectedModelId, loading, selectModel, refreshModels }),
    [models, selectedModelId, loading, selectModel, refreshModels]
  )
  return <ModelContext.Provider value={value}>{children}</ModelContext.Provider>
}

export function useOptionalModel(): ModelState | null {
  return useContext(ModelContext)
}

export function useModel() {
  const context = useContext(ModelContext)
  if (!context) throw new Error("ModelProvider is missing")
  return context
}
