import { afterEach, describe, expect, it, vi } from "vitest"

import { apiClient } from "@/api/client"
import {
  createModelProvider,
  deleteModelProvider,
  discoverProviderModels,
  getModelProvider,
  listModelProviders,
  listModels,
  saveModelProvider,
  testProviderConnection,
} from "@/api/model"

describe("model API envelope unwrapping", () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it("requests grouped catalog by category and unwraps data", async () => {
    const catalog = {
      openai: {
        provider_id: "openai",
        display_name: "OpenAI",
        models: [
          {
            model_id: "gpt-5.6-sol",
            category: "chat" as const,
            capabilities: ["chat" as const, "tools" as const],
          },
        ],
      },
    }
    const apiGet = vi.spyOn(apiClient, "apiGet").mockResolvedValue({
      status: "success",
      data: catalog,
    })

    const result = await listModels("chat")
    expect(apiGet).toHaveBeenCalledWith("/api/models?category=chat", {
      requiresAuth: true,
    })
    expect(result).toEqual(catalog)
  })

  it("unwraps providers list and create response", async () => {
    const providers = [
      {
        provider_id: "openai",
        name: "OpenAI",
        protocol: "openai_compatible" as const,
        base_url: "https://api.openai.com/v1",
        embedding_base_url: "",
        rerank_base_url: "",
        is_enabled: true,
        api_key_env: "",
        has_api_key: true,
        models: [],
      },
    ]
    const apiGet = vi.spyOn(apiClient, "apiGet").mockResolvedValue({
      status: "success",
      data: providers,
    })
    const apiPost = vi.spyOn(apiClient, "apiPost").mockResolvedValue({
      status: "success",
      data: { provider_id: "openai", cache_refreshed: true },
    })

    expect(await listModelProviders()).toEqual(providers)
    expect(apiGet).toHaveBeenCalledWith("/api/models/providers", {
      requiresAuth: true,
    })

    expect(
      await createModelProvider({
        provider_id: "openai",
        name: "OpenAI",
        protocol: "openai_compatible",
        base_url: "https://api.openai.com/v1",
        embedding_base_url: "",
        rerank_base_url: "",
        api_key: "sk-test",
        is_enabled: true,
        models: [],
      })
    ).toEqual({ provider_id: "openai", cache_refreshed: true })
    expect(apiPost).toHaveBeenCalledWith(
      "/api/models/providers",
      expect.objectContaining({ provider_id: "openai", name: "OpenAI" }),
      { requiresAuth: true }
    )
  })

  it("URL-encodes provider IDs across provider detail, save, delete, discover, and test endpoints", async () => {
    const providerId = "org/my provider#1?v=2"
    const encoded = encodeURIComponent(providerId)
    const body = {
      base_url: "https://api.example.com/v1",
      embedding_base_url: "",
      rerank_base_url: "",
      is_enabled: true,
      models: [],
    }
    const apiGet = vi.spyOn(apiClient, "apiGet").mockResolvedValue({
      status: "success",
      data: {
        provider_id: providerId,
        name: "Encoded",
        protocol: "openai_compatible" as const,
        base_url: body.base_url,
        embedding_base_url: "",
        rerank_base_url: "",
        is_enabled: true,
        api_key_env: "",
        has_api_key: false,
        models: [],
      },
    })
    const apiPost = vi.spyOn(apiClient, "apiPost")
      .mockResolvedValueOnce({ status: "success", data: { provider_id: providerId, cache_refreshed: true } })
      .mockResolvedValueOnce({ status: "success", data: [] })
      .mockResolvedValueOnce({
        status: "success",
        data: { success: true, elapsed_ms: 10, error: null, status_code: null },
      })
    const apiDelete = vi.spyOn(apiClient, "apiDelete").mockResolvedValue({
      status: "success",
      data: { provider_id: providerId, cache_refreshed: true },
    })

    await getModelProvider(providerId)
    expect(apiGet).toHaveBeenCalledWith(`/api/models/providers/${encoded}`, {
      requiresAuth: true,
    })

    await saveModelProvider(providerId, body)
    expect(apiPost).toHaveBeenNthCalledWith(1, `/api/models/providers/${encoded}`, body, {
      requiresAuth: true,
    })

    await discoverProviderModels(providerId, body)
    expect(apiPost).toHaveBeenNthCalledWith(2, `/api/models/providers/${encoded}/discover`, body, {
      requiresAuth: true,
    })

    await testProviderConnection(providerId, body)
    expect(apiPost).toHaveBeenNthCalledWith(3, `/api/models/providers/${encoded}/test`, body, {
      requiresAuth: true,
    })

    await deleteModelProvider(providerId)
    expect(apiDelete).toHaveBeenCalledWith(`/api/models/providers/${encoded}`, {
      requiresAuth: true,
    })
  })
})
