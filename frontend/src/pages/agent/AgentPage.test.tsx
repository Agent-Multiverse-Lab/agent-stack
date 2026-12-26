import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"

import { listAgents, getAgentContext, updateAgent } from "@/api/agent"
import { createModelProvider, deleteModelProvider, discoverProviderModels, getModelProvider, listModelProviders, saveModelProvider, testProviderConnection } from "@/api/model"
import chatgptLogo from "@/assets/models/chatgpt-color.svg"
import AgentPage from "@/pages/agent/AgentPage"
import { installBrowserStubs } from "@/test/browserStubs"
import type { Agent } from "@/types/agent"

const refreshModelsMock = vi.fn().mockResolvedValue(undefined)

vi.mock("@/api/agent", () => ({ listAgents: vi.fn(), getAgentContext: vi.fn(), updateAgent: vi.fn() }))
vi.mock("@/api/model", () => ({
  createModelProvider: vi.fn(),
  deleteModelProvider: vi.fn(),
  discoverProviderModels: vi.fn(),
  getModelProvider: vi.fn(),
  listModelProviders: vi.fn(),
  saveModelProvider: vi.fn(),
  testProviderConnection: vi.fn(),
}))
vi.mock("@/context/AuthContext", () => ({
  useAuth: () => ({ accessToken: "test-token" }),
}))
vi.mock("@/context/ModelContext", () => ({
  useOptionalModel: () => ({
    models: [],
    selectedModelId: "",
    loading: false,
    selectModel: vi.fn(),
    refreshModels: refreshModelsMock,
  }),
}))

const agentList: Agent[] = [
  {
    id: "research-agent",
    name: "DB research",
    description: "Research description from the database",
    internal_only: false,
    enabled: true,
  },
  {
    id: "LeaderAgent",
    name: "DB coordinator",
    description: "Coordinator description from the database",
    internal_only: false,
    enabled: true,
  },
  {
    id: "offline-agent",
    name: "DB offline",
    description: "Disabled description from the database",
    internal_only: false,
    enabled: false,
  },
  {
    id: "specialist-agent",
    name: "DB specialist",
    description: "Specialist description from the database",
    internal_only: true,
    enabled: true,
  },
]

beforeEach(() => {
  installBrowserStubs()
  refreshModelsMock.mockResolvedValue(undefined)
  vi.mocked(listAgents).mockResolvedValue(agentList)
  vi.mocked(deleteModelProvider).mockResolvedValue({
    provider_id: "custom",
    cache_refreshed: true,
  })
  vi.mocked(getAgentContext).mockResolvedValue({
    provider_id: "provider", model: "model", system_prompt: "Persisted system prompt", summary_threshold: 64,
    summary_keep_messages: 8, summary_tool_result_token_limit: 250, summary_prompt: "Summarize findings",
    tools: ["search"], mcps: ["documents"], skill_root: "/skill", skills: ["research-brief"],
  })
  vi.mocked(createModelProvider).mockResolvedValue({
    provider_id: "custom",
    cache_refreshed: true,
  })
  vi.mocked(listModelProviders).mockResolvedValue([
    {
      provider_id: "deepseek",
      name: "DeepSeek",
      base_url: "https://api.deepseek.com/v1",
      embedding_base_url: "",
      rerank_base_url: "",
      is_enabled: true,
      api_key_env: "DEEPSEEK_API_KEY",
      has_api_key: true,
      models: [],
    },
  ])
  vi.mocked(getModelProvider).mockResolvedValue({
    provider_id: "deepseek",
    name: "DeepSeek",
    base_url: "https://api.deepseek.com/v1",
    embedding_base_url: "",
    rerank_base_url: "",
    is_enabled: true,
    api_key_env: "",
    has_api_key: true,
    models: [],
  })
})

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
  vi.unstubAllGlobals()
})

it("shows database names and descriptions in one list with independent visibility labels", async () => {
  render(<AgentPage />)

  const leader = await screen.findByRole("article", { name: "DB coordinator" })
  expect(within(leader).getByText("Coordinator description from the database")).toBeTruthy()
  const agents = within(screen.getByRole("region", { name: /^Agents/ }))
  expect(agents.getAllByRole("article").map((article) => article.getAttribute("aria-label")))
    .toEqual(agentList.map((agent) => agent.name))
  expect(agents.getByText("Research description from the database")).toBeTruthy()
  expect(within(agents.getByRole("article", { name: "DB offline" })).getByText("offline-agent")).toBeTruthy()
  expect(within(agents.getByRole("article", { name: "DB offline" })).getByText("Disabled")).toBeTruthy()
  expect(within(agents.getByRole("article", { name: "DB research" })).getByText("Public")).toBeTruthy()
  expect(within(agents.getByRole("article", { name: "DB research" })).getByText("Enabled")).toBeTruthy()
  expect(agents.getByText("Specialist description from the database")).toBeTruthy()
  expect(within(agents.getByRole("article", { name: "DB specialist" })).getByText("Internal")).toBeTruthy()
  expect(within(agents.getByRole("article", { name: "DB specialist" })).getByText("Enabled")).toBeTruthy()
})

it("combines visibility and search without changing counts or refetching the list", async () => {
  render(<AgentPage />)
  await screen.findByRole("article", { name: "DB specialist" })
  expect(screen.getByText("4 agents")).toBeTruthy()
  expect(screen.getByText("3 enabled")).toBeTruthy()
  const filters = within(screen.getByRole("group", { name: "Visibility" }))
  const internal = filters.getByRole("button", { name: "Internal 1" })
  const search = screen.getByRole("textbox", { name: "Search agents" })

  fireEvent.click(internal)
  expect(internal.getAttribute("aria-pressed")).toBe("true")
  expect(screen.getAllByRole("article")).toHaveLength(1)
  fireEvent.change(search, { target: { value: "  LEADERagent " } })
  expect(screen.getByText("No matching agents")).toBeTruthy()
  expect(screen.queryByRole("article")).toBeNull()
  fireEvent.click(filters.getByRole("button", { name: "Public 3" }))
  expect(screen.getByRole("article", { name: "DB coordinator" })).toBeTruthy()
  expect(screen.getAllByRole("article")).toHaveLength(1)

  fireEvent.change(search, { target: { value: "specialist description" } })
  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }))
  expect(screen.getAllByRole("article")).toHaveLength(4)
  expect((search as HTMLInputElement).value).toBe("")
  expect(filters.getByRole("button", { name: "All 4" }).getAttribute("aria-pressed")).toBe("true")
  expect(listAgents).toHaveBeenCalledTimes(1)
})

it("keeps the provider and agent searches separate across tabs", async () => {
  render(<AgentPage />)
  await screen.findByRole("article", { name: "DB specialist" })
  fireEvent.change(screen.getByRole("textbox", { name: "Search agents" }), { target: { value: "DB offline" } })
  fireEvent.click(screen.getByRole("button", { name: "Models" }))
  expect(await screen.findByRole("article", { name: "DeepSeek" })).toBeTruthy()
  fireEvent.change(screen.getByRole("textbox", { name: "Search providers" }), { target: { value: "missing" } })
  expect(screen.getByText("No matching providers")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Clear search" }))
  expect(screen.getByRole("article", { name: "DeepSeek" })).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Agents" }))
  expect(screen.getByRole("article", { name: "DB offline" })).toBeTruthy()
  expect(screen.getAllByRole("article")).toHaveLength(1)
})

it("shows a failed request and retries to load the agents", async () => {
  vi.mocked(listAgents)
    .mockRejectedValueOnce(new Error("Agent service unavailable"))
    .mockResolvedValueOnce(agentList)
  render(<AgentPage />)

  const alert = await screen.findByRole("alert")
  expect(within(alert).getByText("Agent service unavailable")).toBeTruthy()
  fireEvent.click(within(alert).getByRole("button", { name: "Retry" }))

  expect(await screen.findByRole("article", { name: "DB coordinator" })).toBeTruthy()
  await waitFor(() => expect(listAgents).toHaveBeenCalledTimes(2))
  expect(screen.queryByRole("alert")).toBeNull()
})

it("shows the empty state without agent cards or group headings", async () => {
  vi.mocked(listAgents).mockResolvedValue([])
  render(<AgentPage />)

  expect(await screen.findByText("No agents yet")).toBeTruthy()
  expect(screen.queryByRole("article")).toBeNull()
  expect(screen.queryByRole("region")).toBeNull()
})

it("shows internal agents without a leader", async () => {
  vi.mocked(listAgents).mockResolvedValue(agentList.filter((agent) => agent.internal_only))
  render(<AgentPage />)

  expect(await screen.findByRole("article", { name: "DB specialist" })).toBeTruthy()
  expect(screen.getAllByRole("region")).toEqual([
    screen.getByRole("region", { name: /^Agents/ }),
  ])
  expect(screen.queryByText("No agents yet")).toBeNull()
  expect(screen.queryByRole("region", { name: "Main agent" })).toBeNull()
})

it("shows one public agent without an empty group", async () => {
  vi.mocked(listAgents).mockResolvedValue(
    agentList.filter((agent) => agent.id === "LeaderAgent")
  )
  render(<AgentPage />)

  expect(await screen.findByRole("article", { name: "DB coordinator" })).toBeTruthy()
  expect(screen.getAllByRole("region")).toHaveLength(1)
  expect(screen.getAllByRole("article")).toHaveLength(1)
})

it("opens the main agent details, closes with Escape, and opens a different agent", async () => {
  render(<AgentPage />)

  fireEvent.click(await screen.findByRole("button", { name: "View DB coordinator details" }))
  const mainDialog = await screen.findByRole("dialog", { name: "DB coordinator" })
  const mainDetails = within(mainDialog)
  expect(mainDetails.getByRole("heading", { name: "DB coordinator" })).toBeTruthy()
  expect((mainDetails.getByRole("textbox", { name: "Agent name" }) as HTMLInputElement).value)
    .toBe("DB coordinator")
  expect((mainDetails.getByRole("textbox", { name: "Description" }) as HTMLTextAreaElement).value)
    .toBe("Coordinator description from the database")
  expect(mainDetails.getByText("Agent ID")).toBeTruthy()
  expect(mainDetails.getByText("LeaderAgent")).toBeTruthy()
  expect(mainDetails.getByText("Visibility")).toBeTruthy()
  expect(mainDetails.getByText("Public")).toBeTruthy()
  expect(mainDetails.getByRole("switch", { name: "Enable agent" }).getAttribute("aria-checked"))
    .toBe("true")
  const menu = within(mainDetails.getByRole("complementary", { name: "Runtime configuration" }))
  const basic = menu.getByRole("button", { name: "Basic information" })
  expect(basic.getAttribute("aria-pressed")).toBe("true")
  fireEvent.change(mainDetails.getByRole("textbox", { name: "Agent name" }), { target: { value: "Draft" } })
  fireEvent.click(menu.getByRole("button", { name: "Model settings" }))
  expect(basic.getAttribute("aria-pressed")).toBe("false")
  const prompt = await mainDetails.findByRole("textbox", { name: "System prompt" }) as HTMLTextAreaElement
  expect(prompt.value).toBe("Persisted system prompt")
  expect(prompt.readOnly).toBe(true)
  fireEvent.click(menu.getByRole("button", { name: "Summary settings" }))
  expect(mainDetails.getByText("64 K tokens")).toBeTruthy()
  fireEvent.click(menu.getByRole("button", { name: "Tool settings" }))
  expect(mainDetails.getByText("documents")).toBeTruthy()
  fireEvent.click(menu.getByRole("button", { name: "Assigned skills" }))
  expect(mainDetails.getByText("research-brief")).toBeTruthy()
  fireEvent.click(basic)
  expect((mainDetails.getByRole("textbox", { name: "Agent name" }) as HTMLInputElement).value).toBe("Draft")
  expect(getAgentContext).toHaveBeenCalledTimes(1)
  expect(getAgentContext).toHaveBeenCalledWith("LeaderAgent", expect.any(AbortSignal))

  fireEvent.keyDown(mainDialog, { key: "Escape", code: "Escape" })
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())

  fireEvent.click(screen.getByRole("button", { name: "View DB research details" }))
  const researchDialog = await screen.findByRole("dialog", { name: "DB research" })
  const researchDetails = within(researchDialog)
  expect((researchDetails.getByRole("textbox", { name: "Description" }) as HTMLTextAreaElement).value)
    .toBe("Research description from the database")
  expect(researchDetails.getByText("research-agent")).toBeTruthy()
  expect(researchDetails.getByText("Public")).toBeTruthy()
  expect(researchDetails.queryByText("Coordinator description from the database")).toBeNull()

  fireEvent.click(researchDetails.getByRole("button", { name: "Close" }))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
})

it("allows inspecting disabled agents and separately opens subagent details", async () => {
  render(<AgentPage />)

  const disabledTrigger = await screen.findByRole("button", { name: "View DB offline details" })
  expect(disabledTrigger.hasAttribute("disabled")).toBe(false)
  fireEvent.click(disabledTrigger)
  const disabledDialog = await screen.findByRole("dialog", { name: "DB offline" })
  const disabledDetails = within(disabledDialog)
  expect((disabledDetails.getByRole("textbox", { name: "Description" }) as HTMLTextAreaElement).value)
    .toBe("Disabled description from the database")
  expect(disabledDetails.getByText("offline-agent")).toBeTruthy()
  expect(disabledDetails.getByText("Public")).toBeTruthy()
  expect(disabledDetails.getByRole("switch", { name: "Enable agent" }).getAttribute("aria-checked"))
    .toBe("false")

  fireEvent.click(disabledDetails.getByRole("button", { name: "Close" }))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())

  fireEvent.click(screen.getByRole("button", { name: "View DB specialist details" }))
  const subagentDialog = await screen.findByRole("dialog", { name: "DB specialist" })
  const subagentDetails = within(subagentDialog)
  expect((subagentDetails.getByRole("textbox", { name: "Description" }) as HTMLTextAreaElement).value)
    .toBe("Specialist description from the database")
  expect(subagentDetails.getByText("specialist-agent")).toBeTruthy()
  expect(subagentDetails.getByText("Internal")).toBeTruthy()
  expect(subagentDetails.getByRole("switch", { name: "Enable agent" }).getAttribute("aria-checked"))
    .toBe("true")
  expect(subagentDetails.queryByText("offline-agent")).toBeNull()

  fireEvent.click(subagentDetails.getByRole("button", { name: "Close" }))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
})

it("saves edited fields, prevents closing while saving, and reopens the updated main agent", async () => {
  const updated: Agent = {
    ...agentList[1]!,
    name: "Saved coordinator",
    description: "Updated description from the database",
    enabled: false,
  }
  let resolveUpdate!: (agent: Agent) => void
  vi.mocked(updateAgent).mockReturnValue(new Promise((resolve) => { resolveUpdate = resolve }))
  render(<AgentPage />)

  fireEvent.click(await screen.findByRole("button", { name: "View DB coordinator details" }))
  const dialog = await screen.findByRole("dialog", { name: "DB coordinator" })
  const details = within(dialog)
  fireEvent.change(details.getByRole("textbox", { name: "Agent name" }), {
    target: { value: "  Saved coordinator  " },
  })
  fireEvent.change(details.getByRole("textbox", { name: "Description" }), {
    target: { value: updated.description },
  })
  fireEvent.click(details.getByRole("switch", { name: "Enable agent" }))
  fireEvent.click(details.getByRole("button", { name: "Save changes" }))

  await waitFor(() => expect(updateAgent).toHaveBeenCalledWith("LeaderAgent", {
    name: "Saved coordinator",
    description: updated.description,
    enabled: false,
  }))
  expect(details.getByRole("button", { name: /Saving/ }).hasAttribute("disabled")).toBe(true)
  expect(details.getByRole("button", { name: "Cancel" }).hasAttribute("disabled")).toBe(true)
  fireEvent.keyDown(dialog, { key: "Escape", code: "Escape" })
  expect(screen.getByRole("dialog", { name: "DB coordinator" })).toBeTruthy()
  expect(updateAgent).toHaveBeenCalledTimes(1)

  await act(async () => resolveUpdate(updated))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  const main = within(screen.getByRole("region", { name: /^Agents/ }))
  const updatedCard = main.getByRole("article", { name: "Saved coordinator" })
  expect(within(updatedCard).getByText(updated.description)).toBeTruthy()
  expect(within(updatedCard).getByText("Public")).toBeTruthy()
  expect(screen.queryByRole("article", { name: "DB coordinator" })).toBeNull()

  fireEvent.click(screen.getByRole("button", { name: "View Saved coordinator details" }))
  const savedDetails = within(await screen.findByRole("dialog", { name: "Saved coordinator" }))
  expect((savedDetails.getByRole("textbox", { name: "Agent name" }) as HTMLInputElement).value)
    .toBe(updated.name)
  expect((savedDetails.getByRole("textbox", { name: "Description" }) as HTMLTextAreaElement).value)
    .toBe(updated.description)
  expect(savedDetails.getByRole("switch", { name: "Enable agent" }).getAttribute("aria-checked"))
    .toBe("false")
})

it.each(["Cancel", "Close", "Escape"])("discards the unsaved draft when closing with %s", async (closeAction) => {
  render(<AgentPage />)

  fireEvent.click(await screen.findByRole("button", { name: "View DB research details" }))
  const dialog = await screen.findByRole("dialog", { name: "DB research" })
  const details = within(dialog)
  fireEvent.change(details.getByRole("textbox", { name: "Agent name" }), {
    target: { value: "Unsaved name" },
  })
  fireEvent.change(details.getByRole("textbox", { name: "Description" }), {
    target: { value: "Unsaved description" },
  })
  fireEvent.click(details.getByRole("switch", { name: "Enable agent" }))
  if (closeAction === "Escape") {
    fireEvent.keyDown(dialog, { key: "Escape", code: "Escape" })
  } else {
    fireEvent.click(details.getByRole("button", { name: closeAction }))
  }
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  expect(updateAgent).not.toHaveBeenCalled()
  expect(screen.getByRole("article", { name: "DB research" })).toBeTruthy()

  fireEvent.click(screen.getByRole("button", { name: "View DB research details" }))
  const reopened = within(await screen.findByRole("dialog", { name: "DB research" }))
  expect((reopened.getByRole("textbox", { name: "Agent name" }) as HTMLInputElement).value)
    .toBe("DB research")
  expect((reopened.getByRole("textbox", { name: "Description" }) as HTMLTextAreaElement).value)
    .toBe("Research description from the database")
  expect(reopened.getByRole("switch", { name: "Enable agent" }).getAttribute("aria-checked"))
    .toBe("true")
})

it("keeps the draft after a failed save and retries it successfully", async () => {
  const updated: Agent = {
    ...agentList[3]!,
    name: "Updated specialist",
    description: "A draft worth keeping",
  }
  vi.mocked(updateAgent)
    .mockRejectedValueOnce(new Error("Agent update unavailable"))
    .mockResolvedValueOnce(updated)
  render(<AgentPage />)

  fireEvent.click(await screen.findByRole("button", { name: "View DB specialist details" }))
  const details = within(await screen.findByRole("dialog", { name: "DB specialist" }))
  fireEvent.change(details.getByRole("textbox", { name: "Agent name" }), {
    target: { value: updated.name },
  })
  fireEvent.change(details.getByRole("textbox", { name: "Description" }), {
    target: { value: updated.description },
  })
  fireEvent.click(details.getByRole("button", { name: "Save changes" }))

  const alert = await details.findByRole("alert")
  expect(alert).toBeTruthy()
  expect(alert.closest("form")).toBeNull()
  expect(details.getByText("Agent update unavailable")).toBeTruthy()
  expect((details.getByRole("textbox", { name: "Agent name" }) as HTMLInputElement).value)
    .toBe(updated.name)
  expect((details.getByRole("textbox", { name: "Description" }) as HTMLTextAreaElement).value)
    .toBe(updated.description)
  fireEvent.click(details.getByRole("button", { name: "Save changes" }))

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  expect(updateAgent).toHaveBeenCalledTimes(2)
  expect(updateAgent).toHaveBeenLastCalledWith("specialist-agent", {
    name: updated.name,
    description: updated.description,
    enabled: true,
  })
  expect(within(screen.getByRole("region", { name: /^Agents/ }))
    .getByRole("article", { name: updated.name })).toBeTruthy()
})

it("rejects a whitespace-only name and lets a disabled agent be enabled and saved", async () => {
  const updated: Agent = { ...agentList[2]!, enabled: true }
  vi.mocked(updateAgent).mockResolvedValue(updated)
  render(<AgentPage />)

  fireEvent.click(await screen.findByRole("button", { name: "View DB offline details" }))
  const details = within(await screen.findByRole("dialog", { name: "DB offline" }))
  const nameInput = details.getByRole("textbox", { name: "Agent name" })
  fireEvent.change(nameInput, { target: { value: "   " } })
  expect(details.getByRole("alert").textContent).toBe("Agent name cannot be empty")
  const save = details.getByRole("button", { name: "Save changes" })
  expect(save.hasAttribute("disabled")).toBe(true)
  fireEvent.click(save)
  expect(updateAgent).not.toHaveBeenCalled()

  fireEvent.change(nameInput, { target: { value: "DB offline" } })
  fireEvent.click(details.getByRole("switch", { name: "Enable agent" }))
  expect(details.getByRole("switch", { name: "Enable agent" }).getAttribute("aria-checked"))
    .toBe("true")
  fireEvent.click(details.getByRole("button", { name: "Save changes" }))

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  expect(updateAgent).toHaveBeenCalledWith("offline-agent", {
    name: "DB offline",
    description: "Disabled description from the database",
    enabled: true,
  })
  expect(within(screen.getByRole("article", { name: "DB offline" })).getByText("Public"))
    .toBeTruthy()
})

it("renders the management header, switches between Agents and Models tabs, and refreshes agents", async () => {
  render(<AgentPage />)
  await screen.findByRole("article", { name: "DB coordinator" })
  expect(screen.getByRole("heading", { name: "Agent management", level: 1 })).toBeTruthy()
  expect(screen.queryByRole("main")).toBeNull()

  const agentsButton = screen.getByRole("button", { name: "Agents" })
  const modelsButton = screen.getByRole("button", { name: "Models" })
  expect(agentsButton.getAttribute("aria-pressed")).toBe("true")
  expect(agentsButton.className).toContain("bg-selection")
  expect(modelsButton.getAttribute("aria-pressed")).toBe("false")
  expect(modelsButton.className).not.toContain("bg-selection")

  fireEvent.click(screen.getByRole("button", { name: "Refresh agents" }))
  await waitFor(() => expect(listAgents).toHaveBeenCalledTimes(2))
  expect(await screen.findByRole("heading", { name: /^Agents/ })).toBeTruthy()

  fireEvent.click(modelsButton)
  expect(modelsButton.getAttribute("aria-pressed")).toBe("true")
  expect(modelsButton.className).toContain("bg-selection")
  expect(agentsButton.getAttribute("aria-pressed")).toBe("false")
  expect(agentsButton.className).not.toContain("bg-selection")
  expect(screen.queryByRole("button", { name: "Refresh agents" })).toBeNull()
  const providerCard = await screen.findByRole("article", { name: "DeepSeek" })
  expect(within(providerCard).getByText("Enabled")).toBeTruthy()
  const refreshProviders = screen.getByRole("button", { name: "Refresh model providers" })
  await waitFor(() => expect(refreshProviders.hasAttribute("disabled")).toBe(false))
  fireEvent.click(refreshProviders)
  await waitFor(() => expect(listModelProviders).toHaveBeenCalledTimes(2))
  await screen.findByRole("article", { name: "DeepSeek" })
  fireEvent.click(screen.getByRole("button", { name: "DeepSeek" }))
  const providerDialog = await screen.findByRole("dialog", { name: "DeepSeek" })
  expect(within(providerDialog).getByLabelText("API Key")).toBeTruthy()
  expect(within(providerDialog).queryByLabelText("API Key Env")).toBeNull()
  expect(within(providerDialog).getByRole("button", { name: "Test model connection" })).toBeTruthy()
  expect(within(providerDialog).queryByLabelText("Embedding Base URL")).toBeNull()
  fireEvent.click(within(providerDialog).getByRole("button", { name: "Advanced endpoints" }))
  expect(await within(providerDialog).findByLabelText("Embedding Base URL")).toBeTruthy()
  fireEvent.click(within(providerDialog).getByRole("button", { name: "Cancel" }))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())

  fireEvent.click(agentsButton)
  expect(agentsButton.getAttribute("aria-pressed")).toBe("true")
  expect(await screen.findByRole("article", { name: "DB coordinator" })).toBeTruthy()
})

it("allows creating a new model provider from the Models tab", async () => {
  render(<AgentPage />)
  await screen.findByRole("article", { name: "DB coordinator" })
  fireEvent.click(screen.getByRole("button", { name: "Models" }))
  await screen.findByRole("article", { name: "DeepSeek" })

  fireEvent.click(screen.getByRole("button", { name: "Add provider" }))
  const createDialog = await screen.findByRole("dialog", { name: "Add provider" })
  fireEvent.change(within(createDialog).getByLabelText("Provider ID"), {
    target: { value: "custom" },
  })
  fireEvent.change(within(createDialog).getByLabelText("Display name"), {
    target: { value: "Custom" },
  })
  fireEvent.change(within(createDialog).getByLabelText("Base URL"), {
    target: { value: "https://api.openai.com/v1" },
  })
  fireEvent.change(within(createDialog).getByLabelText("API Key"), {
    target: { value: "OPENAI_API_KEY" },
  })
  fireEvent.click(within(createDialog).getByRole("button", { name: "Create" }))

  await waitFor(() =>
    expect(createModelProvider).toHaveBeenCalledWith({
      provider_id: "custom",
      name: "Custom",
      protocol: "openai_compatible",
      base_url: "https://api.openai.com/v1",
      embedding_base_url: "",
      rerank_base_url: "",
      api_key: "OPENAI_API_KEY",
      is_enabled: false,
      models: [],
    })
  )
})

it("keeps builtin environment metadata out of provider save, test and discovery requests", async () => {
  vi.mocked(testProviderConnection).mockResolvedValue({ success: true, elapsed_ms: 12, error: null, status_code: null })
  vi.mocked(discoverProviderModels).mockResolvedValue([])
  vi.mocked(saveModelProvider).mockResolvedValue({ provider_id: "deepseek", cache_refreshed: true })
  render(<AgentPage />)
  await screen.findByRole("article", { name: "DB coordinator" })
  fireEvent.click(screen.getByRole("button", { name: "Models" }))
  fireEvent.click(await screen.findByRole("button", { name: "DeepSeek" }))
  const dialog = within(await screen.findByRole("dialog", { name: "DeepSeek" }))
  expect(dialog.queryByLabelText("API Key Env")).toBeNull()
  fireEvent.change(dialog.getByLabelText("API Key"), { target: { value: "sk-draft" } })
  const expected = {
    base_url: "https://api.deepseek.com/v1",
    embedding_base_url: "",
    rerank_base_url: "",
    is_enabled: true,
    api_key: "sk-draft",
    models: [],
  }
  fireEvent.click(dialog.getByRole("button", { name: "Test model connection" }))
  await waitFor(() => expect(testProviderConnection).toHaveBeenCalledWith("deepseek", expected))
  const discover = dialog.getByRole("button", { name: "Discover models" })
  await waitFor(() => expect(discover.hasAttribute("disabled")).toBe(false))
  fireEvent.click(discover)
  await waitFor(() => expect(discoverProviderModels).toHaveBeenCalledWith("deepseek", expected))
  const selection = within(await screen.findByRole("dialog", { name: "Select chat models" }))
  fireEvent.click(selection.getByRole("button", { name: "Cancel" }))
  fireEvent.click(dialog.getByRole("button", { name: "Save" }))
  await waitFor(() => expect(saveModelProvider).toHaveBeenCalledWith("deepseek", expected))
  expect(refreshModelsMock).toHaveBeenCalledTimes(1)
})

it("keeps unsaved provider edits off cards, discards drafts on cancel, and disables Save until dirty", async () => {
  render(<AgentPage />)
  await screen.findByRole("article", { name: "DB coordinator" })
  fireEvent.click(screen.getByRole("button", { name: "Models" }))
  const card = await screen.findByRole("article", { name: "DeepSeek" })
  expect(within(card).getByText("Enabled")).toBeTruthy()

  fireEvent.click(screen.getByRole("button", { name: "DeepSeek" }))
  const dialog = within(await screen.findByRole("dialog", { name: "DeepSeek" }))
  expect(dialog.getByRole("button", { name: "Save" }).hasAttribute("disabled")).toBe(true)

  fireEvent.click(dialog.getByRole("switch", { name: "Enable provider" }))
  fireEvent.change(dialog.getByLabelText("Base URL"), {
    target: { value: "https://unsaved.example.com/v1" },
  })
  expect(dialog.getByRole("button", { name: "Save" }).hasAttribute("disabled")).toBe(false)
  // Card continues reflecting committed provider state, not the open draft.
  expect(within(card).getByText("Enabled")).toBeTruthy()
  expect(within(card).queryByText("Disabled")).toBeNull()

  fireEvent.click(dialog.getByRole("button", { name: "Cancel" }))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  expect(within(card).getByText("Enabled")).toBeTruthy()

  // Reopening clones a fresh committed draft.
  fireEvent.click(screen.getByRole("button", { name: "DeepSeek" }))
  const reopened = within(await screen.findByRole("dialog", { name: "DeepSeek" }))
  expect(reopened.getByRole("switch", { name: "Enable provider" }).getAttribute("aria-checked")).toBe("true")
  expect((reopened.getByLabelText("Base URL") as HTMLInputElement).value).toBe("https://api.deepseek.com/v1")
  expect(reopened.getByRole("button", { name: "Save" }).hasAttribute("disabled")).toBe(true)
})

it("maps OpenAI to chatgpt-color logo, hides delete for built-in providers, and deletes custom providers after confirmation", async () => {
  vi.mocked(listModelProviders).mockResolvedValue([
    {
      provider_id: "openai",
      name: "OpenAI",
      base_url: "https://api.openai.com/v1",
      embedding_base_url: "",
      rerank_base_url: "",
      is_enabled: true,
      api_key_env: "OPENAI_API_KEY",
      has_api_key: true,
      models: [],
    },
    {
      provider_id: "custom-llm",
      name: "Custom LLM",
      base_url: "https://llm.example.com/v1",
      embedding_base_url: "",
      rerank_base_url: "",
      is_enabled: false,
      api_key_env: "",
      has_api_key: false,
      models: [],
    },
  ])
  render(<AgentPage />)
  await screen.findByRole("article", { name: "DB coordinator" })
  fireEvent.click(screen.getByRole("button", { name: "Models" }))

  const openaiCard = await screen.findByRole("article", { name: "OpenAI" })
  const logoImg = openaiCard.querySelector("img")
  expect(logoImg?.getAttribute("src")).toBe(chatgptLogo)

  // Built-in provider cannot be deleted.
  fireEvent.click(screen.getByRole("button", { name: "OpenAI" }))
  const openaiDialog = within(await screen.findByRole("dialog", { name: "OpenAI" }))
  expect(openaiDialog.queryByRole("button", { name: "Delete provider" })).toBeNull()
  fireEvent.click(openaiDialog.getByRole("button", { name: "Cancel" }))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())

  // Custom provider can be deleted after confirmation.
  fireEvent.click(screen.getByRole("button", { name: "Custom LLM" }))
  const customDialog = within(await screen.findByRole("dialog", { name: "Custom LLM" }))
  fireEvent.click(customDialog.getByRole("button", { name: "Delete provider" }))
  expect(deleteModelProvider).not.toHaveBeenCalled()

  const confirmDialog = within(await screen.findByRole("dialog", { name: "Delete provider" }))
  fireEvent.click(confirmDialog.getByRole("button", { name: "Delete" }))

  await waitFor(() => expect(deleteModelProvider).toHaveBeenCalledWith("custom-llm"))
  await waitFor(() => expect(screen.queryByRole("article", { name: "Custom LLM" })).toBeNull())
  expect(refreshModelsMock).toHaveBeenCalled()
})

it("validates provider_id format and length inline and enforces maxLength on create provider form", async () => {
  render(<AgentPage />)
  await screen.findByRole("article", { name: "DB coordinator" })
  fireEvent.click(screen.getByRole("button", { name: "Models" }))
  await screen.findByRole("article", { name: "DeepSeek" })

  fireEvent.click(screen.getByRole("button", { name: "Add provider" }))
  const createDialog = within(await screen.findByRole("dialog", { name: "Add provider" }))
  const idInput = createDialog.getByLabelText("Provider ID") as HTMLInputElement
  const nameInput = createDialog.getByLabelText("Display name") as HTMLInputElement
  expect(idInput.maxLength).toBe(64)
  expect(nameInput.maxLength).toBe(255)

  fireEvent.change(idInput, { target: { value: "bad/id?x#1" } })
  expect(createDialog.getByRole("alert")).toBeTruthy()
  expect(createDialog.getByRole("button", { name: "Create" }).hasAttribute("disabled")).toBe(true)

  fireEvent.change(idInput, { target: { value: "a".repeat(65) } })
  expect(createDialog.getByText("Provider ID must be 64 characters or fewer")).toBeTruthy()
  expect(createDialog.getByRole("button", { name: "Create" }).hasAttribute("disabled")).toBe(true)

  fireEvent.change(idInput, { target: { value: "valid_provider-1.0" } })
  expect(createDialog.queryByRole("alert")).toBeNull()
  fireEvent.change(nameInput, { target: { value: "Valid Provider" } })
  fireEvent.change(createDialog.getByLabelText("Base URL"), {
    target: { value: "https://api.example.com/v1" },
  })
  fireEvent.click(createDialog.getByRole("button", { name: "Create" }))

  await waitFor(() => expect(createModelProvider).toHaveBeenCalledTimes(1))
  expect(refreshModelsMock).toHaveBeenCalled()
})

it("retries agent configuration errors, formats model without empty provider prefix, and adds title tooltips on summary metrics", async () => {
  vi.mocked(getAgentContext)
    .mockRejectedValueOnce(new Error("Context unavailable"))
    .mockResolvedValueOnce({
      provider_id: "",
      model: "gpt-4o",
      system_prompt: "Prompt",
      summary_threshold: 64,
      summary_keep_messages: 8,
      summary_tool_result_token_limit: 250,
      summary_prompt: "",
      tools: [],
      mcps: [],
      skill_root: "",
      skills: [],
    })
  render(<AgentPage />)

  fireEvent.click(await screen.findByRole("button", { name: "View DB coordinator details" }))
  const dialog = within(await screen.findByRole("dialog", { name: "DB coordinator" }))
  fireEvent.click(dialog.getByRole("button", { name: "Model settings" }))
  const alert = await dialog.findByRole("alert")
  expect(within(alert).getByText("Context unavailable")).toBeTruthy()

  fireEvent.click(within(alert).getByRole("button", { name: "Retry" }))
  const modelInput = await dialog.findByRole("textbox", { name: "Agent model" }) as HTMLInputElement
  expect(modelInput.value).toBe("gpt-4o")
  fireEvent.click(dialog.getByRole("button", { name: "Summary settings" }))
  expect(dialog.getByText("Summary threshold").getAttribute("title")).toBe("Summary threshold")
  expect(dialog.getByText("Recent messages retained").getAttribute("title")).toBe("Recent messages retained")
  expect(dialog.getByText("Tool result token limit").getAttribute("title")).toBe("Tool result token limit")
})

it("mounts create-provider dialog on list error, supports form Enter submit, readable protocol labels, and URL change API key hint", async () => {
  vi.mocked(listModelProviders)
    .mockRejectedValueOnce(new Error("Providers unavailable"))
    .mockResolvedValueOnce([
      {
        provider_id: "deepseek",
        name: "DeepSeek",
        base_url: "https://api.deepseek.com/v1",
        embedding_base_url: "",
        rerank_base_url: "",
        is_enabled: true,
        api_key_env: "DEEPSEEK_API_KEY",
        has_api_key: true,
        models: [],
      },
    ])
  render(<AgentPage />)
  await screen.findByRole("article", { name: "DB coordinator" })
  fireEvent.click(screen.getByRole("button", { name: "Models" }))
  await screen.findByRole("alert")

  fireEvent.click(screen.getByRole("button", { name: "Add provider" }))
  const createDialog = within(await screen.findByRole("dialog", { name: "Add provider" }))
  const idInput = createDialog.getByLabelText("Provider ID") as HTMLInputElement
  expect(idInput.placeholder).toBe("custom-provider")
  expect(createDialog.getByText("OpenAI Compatible")).toBeTruthy()
  fireEvent.change(idInput, { target: { value: "custom-enter" } })
  fireEvent.change(createDialog.getByLabelText("Display name"), { target: { value: "Custom Enter" } })
  fireEvent.change(createDialog.getByLabelText("Base URL"), { target: { value: "https://api.example.com/v1" } })
  fireEvent.submit(idInput.closest("form")!)

  await waitFor(() => expect(createModelProvider).toHaveBeenCalledTimes(1))
  await screen.findByRole("article", { name: "DeepSeek" })

  fireEvent.click(screen.getByRole("button", { name: "DeepSeek" }))
  const editDialog = within(await screen.findByRole("dialog", { name: "DeepSeek" }))
  expect(editDialog.queryByText("Changing the service URL requires re-entering the API key.")).toBeNull()
  fireEvent.change(editDialog.getByLabelText("Base URL"), {
    target: { value: "https://proxy.deepseek.com/v1" },
  })
  expect(editDialog.getByText("Changing the service URL requires re-entering the API key.")).toBeTruthy()
  fireEvent.change(editDialog.getByLabelText("API Key"), {
    target: { value: "sk-new-key" },
  })
  expect(editDialog.queryByText("Changing the service URL requires re-entering the API key.")).toBeNull()
})
