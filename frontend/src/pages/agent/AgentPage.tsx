import { useEffect, useState } from "react"
import { Bot, Plus, RefreshCw, Search, X } from "lucide-react"
import { Link, useSearchParams } from "react-router"

import { listAgents } from "@/api/agent"
import { ThemeToggle } from "@/components/common/ThemeToggle"
import { Button, buttonVariants } from "@/components/ui/button"
import { Empty, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@/components/ui/input-group"
import { Spinner } from "@/components/ui/spinner"
import { useAuth } from "@/context/AuthContext"
import { useTranslation } from "@/i18n"
import { cn } from "@/lib/utils"
import { AgentCard } from "@/pages/agent/components/AgentCard"
import { CreateAgentDialog } from "@/pages/agent/components/CreateAgentDialog"
import { McpCatalog } from "@/pages/agent/components/extensions/McpCatalog"
import { Skill } from "@/pages/agent/components/extensions/Skill"
import { ToolCatalog } from "@/pages/agent/components/extensions/ToolCatalog"
import { ApiIntegrationPanel } from "@/pages/agent/components/integration/ApiIntegrationPanel"
import { ModelProviderCards } from "@/pages/agent/components/ModelProviderCards"
import type { Agent } from "@/types/agent"

const tabStyle = "h-7 rounded-md px-2 text-[13px] font-medium text-muted-foreground focus-visible:ring-inset @min-[460px]/agents:px-2.5"

const tabs = [
  { key: "agents", label: "Agents" },
  { key: "models", label: "Models" },
  { key: "tools", label: "Tools" },
  { key: "skills", label: "Skills" },
  { key: "mcp", label: "MCP" },
  { key: "integration", label: "API integration" },
] as const
type AgentPageTab = (typeof tabs)[number]["key"]
type Visibility = "All" | "Public" | "Internal"

export default function AgentPage() {
  const { t } = useTranslation()
  const { user } = useAuth()
  const [params, setParams] = useSearchParams()
  const tab = params.get("tab")
  const activeTab = tab === "providers" ? "models" : tabs.find(({ key }) => key === tab)?.key ?? "agents"
  const focusedAgent = params.get("agent") ?? ""
  const skillProps = { isAdmin: user?.is_admin, initialSearch: focusedAgent }

  function showTab(key: AgentPageTab, agentId?: string) {
    const next = new URLSearchParams(params)
    next.set("tab", key)
    if (agentId) next.set("agent", agentId)
    else next.delete("agent")
    setParams(next, { replace: true })
  }

  const [creation, setCreation] = useState<{ source?: Agent } | null>(null)
  const [createProviderOpen, setCreateProviderOpen] = useState(false)
  const [modelsRefreshVersion, setModelsRefreshVersion] = useState(0)
  const [modelsLoading, setModelsLoading] = useState(false)
  const [allAgents, setAllAgents] = useState<Agent[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [refreshVersion, setRefreshVersion] = useState(0)
  const [visibility, setVisibility] = useState<Visibility>("All")
  const [agentSearch, setAgentSearch] = useState("")
  const [providerSearch, setProviderSearch] = useState("")

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError("")
    void listAgents(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setAllAgents(data)
      })
      .catch((caught: unknown) => {
        if (!controller.signal.aborted) {
          setError(caught instanceof Error ? caught.message : t("Request failed"))
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [refreshVersion, t])

  const isAgents = activeTab === "agents"
  const search = isAgents ? agentSearch : providerSearch
  const setSearch = isAgents ? setAgentSearch : setProviderSearch
  const isLoading = isAgents ? loading : modelsLoading
  const refresh = () => setRefreshVersion((version) => version + 1)
  const refreshModels = () => setModelsRefreshVersion((version) => version + 1)

  const internalCount = allAgents.filter((agent) => agent.internal_only).length
  const filters = [
    { label: "All", count: allAgents.length },
    { label: "Public", count: allAgents.length - internalCount },
    { label: "Internal", count: internalCount },
  ] as const
  const query = agentSearch.trim().toLowerCase()
  const visibleAgents = allAgents.filter((agent) => {
    if (agent.id === focusedAgent) return true
    if (visibility !== "All" && agent.internal_only !== (visibility === "Internal")) return false
    return !query || [agent.name, agent.id, agent.description].some((value) => value.toLowerCase().includes(query))
  })

  const handleAgentUpdated = (updated: Agent) => {
    setAllAgents((current) =>
      current.map((agent) => (agent.id === updated.id ? updated : agent))
    )
  }

  return (
    <div className="@container/agents flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden bg-background text-foreground">
      <header className="flex min-h-12 shrink-0 flex-wrap items-center gap-x-3 gap-y-2 border-b bg-card px-(--page-padding) py-2">
        <h1 className="shrink-0 text-[16px] font-semibold">{t("Agent management")}</h1>
        <div
          className="order-last flex w-full min-w-0 flex-wrap items-center gap-0.5 @min-[920px]/agents:order-none @min-[920px]/agents:w-auto @min-[920px]/agents:border-l @min-[920px]/agents:border-input @min-[920px]/agents:pl-3"
          role="group"
          aria-label={t("Agent management")}
        >
          {tabs.map(({ key, label }) => (
            <Button
              key={key}
              type="button"
              variant="ghost"
              aria-pressed={activeTab === key}
              className={cn(
                tabStyle,
                activeTab === key && "bg-selection font-semibold text-selection-foreground hover:bg-selection hover:text-selection-foreground"
              )}
              onClick={() => showTab(key)}
            >
              {t(label)}
            </Button>
          ))}
          <Link to="/schedules" className={cn(buttonVariants({ variant: "ghost" }), tabStyle)}>
            {t("Schedules")}
          </Link>
        </div>
        <div className="ml-auto flex items-center gap-2">
          {isAgents && !loading && !error && (
            <div className="flex gap-x-3 text-xs text-muted-foreground tabular-nums @max-[390px]/agents:hidden">
              <span>{t("{{count}} agents", { count: allAgents.length })}</span>
              <span>{t("{{count}} enabled", { count: allAgents.filter((agent) => agent.enabled).length })}</span>
            </div>
          )}
          <ThemeToggle />
        </div>
      </header>

      <div key={activeTab} className="min-h-0 flex-1 overflow-y-auto px-(--page-padding) py-4">
        {(isAgents || activeTab === "models") && (
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2 @min-[460px]/agents:gap-4">
            <InputGroup className="h-8 min-w-0 flex-[1_1_116px] @min-[460px]/agents:max-w-[280px]">
              <InputGroupAddon><Search className="size-3.5" aria-hidden /></InputGroupAddon>
              <InputGroupInput
                aria-label={t(isAgents ? "Search agents" : "Search providers")}
                placeholder={t(isAgents ? "Search agents" : "Search providers")}
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
              {search && (
                <InputGroupAddon align="inline-end">
                  <InputGroupButton size="icon-xs" aria-label={t("Clear search")} onClick={() => setSearch("")}>
                    <X aria-hidden />
                  </InputGroupButton>
                </InputGroupAddon>
              )}
            </InputGroup>
            <div className="ml-auto flex items-center gap-2">
              <Button
                type="button"
                variant="outline"
                size="icon"
                onClick={isAgents ? refresh : refreshModels}
                disabled={isLoading}
                aria-label={t(isAgents ? "Refresh agents" : "Refresh model providers")}
              >
                <RefreshCw className={cn("size-3.5", isLoading && "animate-spin motion-reduce:animate-none")} aria-hidden />
              </Button>
              {isAgents && user?.is_admin && !loading && !error && (
                <Button type="button" className="gap-1.5 px-2.5 @max-[360px]/agents:size-8 @max-[360px]/agents:p-0" title={t("New agent")} onClick={() => setCreation({})}>
                  <Plus className="size-3.5" aria-hidden /><span className="@max-[360px]/agents:sr-only">{t("New agent")}</span>
                </Button>
              )}
              {activeTab === "models" && (
                <Button type="button" onClick={() => setCreateProviderOpen(true)}>
                  <Plus className="size-3.5" aria-hidden />
                  {t("Add provider")}
                </Button>
              )}
            </div>
          </div>
        )}
        {isAgents && user?.is_admin && creation && (
          <CreateAgentDialog
            key={user.uid}
            agents={allAgents}
            initialSource={creation.source}
            onClose={() => setCreation(null)}
            onRefresh={() => {
              setAgentSearch("")
              setVisibility("All")
              refresh()
            }}
          />
        )}
        {activeTab === "tools" ? (
          <ToolCatalog key={user?.uid} />
        ) : activeTab === "skills" ? (
          <Skill key={`${user?.uid}:${focusedAgent}`} {...skillProps} />
        ) : activeTab === "mcp" ? (
          <McpCatalog key={user?.uid} isAdmin={user?.is_admin} />
        ) : activeTab === "integration" ? (
          <ApiIntegrationPanel key={user?.uid} agents={allAgents} loadingAgents={loading} agentError={error} refreshAgents={refresh} />
        ) : activeTab === "models" ? (
          <ModelProviderCards
            createOpen={createProviderOpen}
            onCreateOpenChange={setCreateProviderOpen}
            reloadTrigger={modelsRefreshVersion}
            onLoadingChange={setModelsLoading}
            searchQuery={providerSearch}
          />
        ) : loading ? (
          <div className="flex min-h-60 items-center justify-center gap-2 text-sm text-muted-foreground" role="status">
            <Spinner className="size-5 motion-reduce:animate-none" />
            {t("Loading...")}
          </div>
        ) : error ? (
          <div className="flex min-h-60 flex-col items-center justify-center gap-3 text-center" role="alert">
            <p className="text-sm font-medium">{t("Load failed")}</p>
            <p className="max-w-lg text-sm text-muted-foreground">{error}</p>
            <Button variant="outline" onClick={refresh}>{t("Retry")}</Button>
          </div>
        ) : !allAgents.length ? (
          <Empty className="min-h-60">
            <EmptyMedia><Bot aria-hidden /></EmptyMedia>
            <EmptyTitle>{t("No agents yet")}</EmptyTitle>
          </Empty>
        ) : (
          <section className="space-y-4" aria-labelledby="agents-heading">
            {focusedAgent && !allAgents.some((agent) => agent.id === focusedAgent) && (
              <div role="alert" className="flex items-center justify-between gap-2 rounded-lg bg-muted px-3 py-2 text-sm">
                {t("This agent is unavailable.")}
                <Button variant="ghost" size="icon-sm" aria-label={t("Close")} onClick={() => showTab("agents")}>
                  <X aria-hidden />
                </Button>
              </div>
            )}
            <h2 id="agents-heading" className="sr-only">{t("Agents")}</h2>
            <div className="flex flex-wrap items-center gap-2" role="group" aria-label={t("Visibility")}>
              {filters.map(({ label, count }) => (
                <Button
                  key={label}
                  type="button"
                  variant="ghost"
                  aria-pressed={visibility === label}
                  className={cn(
                    "gap-1.5 rounded-md px-3 text-xs text-muted-foreground",
                    visibility === label && "bg-muted font-medium text-foreground"
                  )}
                  onClick={() => setVisibility(label)}
                >
                  {t(label)}{" "}
                  <span className="text-muted-foreground tabular-nums">{count}</span>
                </Button>
              ))}
            </div>
            {visibleAgents.length ? (
              <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,320px),1fr))] gap-4">
                {visibleAgents.map((agent) => (
                  <li key={agent.id} className="min-w-0">
                    <AgentCard
                      agent={agent}
                      open={agent.id === focusedAgent}
                      onOpenChange={(open) => showTab("agents", open ? agent.id : undefined)}
                      onDuplicate={user?.is_admin ? () => setCreation({ source: agent }) : undefined}
                      onUpdated={handleAgentUpdated}
                    />
                  </li>
                ))}
              </ul>
            ) : (
              <Empty className="min-h-60">
                <EmptyTitle>{t("No matching agents")}</EmptyTitle>
                <Button variant="outline" onClick={() => { setAgentSearch(""); setVisibility("All") }}>
                  {t("Clear filters")}
                </Button>
              </Empty>
            )}
          </section>
        )}
      </div>
    </div>
  )
}
