import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import * as api from "@/api/model"
import { installBrowserStubs } from "@/test/browserStubs"
import { ModelProviderCards } from "./ModelProviderCards"

vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ accessToken: "test" }) }))
vi.mock("@/context/ModelContext", () => ({ useOptionalModel: () => null }))

beforeEach(installBrowserStubs)
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it("explicitly enables an image model and keeps it out of chat discovery", async () => {
  const id = "qwen-image-2.0"
  const chat = { model_id: "chat", category: "chat" as const, capabilities: [] }
  const provider = {
    provider_id: "dashscope", name: "Qwen", base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    embedding_base_url: "", rerank_base_url: "", is_enabled: true, has_api_key: true, api_key_env: "DASHSCOPE_API_KEY",
    image_model_option: id, models: [chat],
  }
  vi.spyOn(api, "listModelProviders").mockResolvedValue([provider])
  vi.spyOn(api, "getModelProvider").mockResolvedValue(provider)
  vi.spyOn(api, "discoverProviderModels").mockResolvedValue([chat])
  const save = vi.spyOn(api, "saveModelProvider").mockResolvedValue({ provider_id: "dashscope", cache_refreshed: true })
  render(<ModelProviderCards createOpen={false} onCreateOpenChange={() => {}} />)
  fireEvent.click(await screen.findByRole("button", { name: "Qwen" }))
  const settings = within(await screen.findByRole("dialog", { name: "Qwen" }))
  expect(settings.getByText("Image generation and editing")).toBeTruthy()
  const checkbox = settings.getByRole("checkbox", { name: id })
  expect(checkbox.getAttribute("aria-checked")).toBe("false")
  fireEvent.click(checkbox)
  fireEvent.click(settings.getByRole("button", { name: "Discover models" }))
  const discovery = within(await screen.findByRole("dialog", { name: "Select chat models" }))
  expect(discovery.queryByText(id)).toBeNull()
  fireEvent.click(discovery.getByRole("button", { name: "Confirm" }))
  await waitFor(() => expect(checkbox.getAttribute("aria-checked")).toBe("true"))
  fireEvent.click(settings.getByRole("button", { name: "Save" }))
  await waitFor(() => expect(save).toHaveBeenCalledWith("dashscope", {
    base_url: provider.base_url, embedding_base_url: "", rerank_base_url: "", is_enabled: true,
    models: [chat, { model_id: id, category: "image", capabilities: [] }],
  }))
})
