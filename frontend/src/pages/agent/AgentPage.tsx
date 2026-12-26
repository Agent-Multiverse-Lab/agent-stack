import { useEffect, useState } from "react"
import { Bot, Plus, RefreshCw } from "lucide-react"

import { listAgents } from "@/api/agent"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Empty, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { AgentCard } from "@/pages/agent/components/AgentCard"
import { ModelProviderCards } from "@/pages/agent/components/ModelProviderCards"
import type { Agent } from "@/types/agent"

type AgentPageTab = "agents" | "models"
const CARD_GRID_CLASS = "grid gap-4 sm:grid-cols-2 lg:grid-cols-3"

export default function AgentPage() {
  const { t } = useTranslation()
  const [activeTab, setActiveTab] = useState<AgentPageTab>("agents")
  const [createProviderOpen, setCreateProviderOpen] = useState(false)
  const [modelsRefreshVersion, setModelsRefreshVersion] = useState(0)
  const [modelsLoading, setModelsLoading] = useState(false)
  const [allAgents, setAllAgents] = useState<Agent[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [refreshVersion, setRefreshVersion] = useState(0)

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

  const hasAgents = allAgents.length > 0
  const refresh = () => setRefreshVersion((version) => version + 1)
  const refreshModels = () => setModelsRefreshVersion((version) => version + 1)

  const handleAgentUpdated = (updated: Agent) => {
    setAllAgents((current) =>
      current.map((agent) => (agent.id === updated.id ? updated : agent))
    )
  }

  return (
    <div className="flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden bg-background text-foreground">
      <header className="flex h-12 shrink-0 items-center justify-between gap-4 border-b border-border bg-card px-[14px] sm:px-(--page-padding)">
        <div className="flex min-w-0 items-center gap-3">
          <h1 className="truncate text-sm font-medium">{t("Agent")}</h1>
          <div
            className="flex items-center gap-0.5 rounded-lg border border-border/60 bg-muted/60 p-0.5"
            role="group"
            aria-label={t("Agent")}
          >
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-pressed={activeTab === "agents"}
              className={
                activeTab === "agents"
                  ? "h-6 rounded-md bg-selection px-2.5 text-xs font-medium text-selection-foreground hover:bg-selection hover:text-selection-foreground"
                  : "h-6 rounded-md px-2.5 text-xs text-muted-foreground hover:text-foreground"
              }
              onClick={() => setActiveTab("agents")}
            >
              {t("Agents")}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-pressed={activeTab === "models"}
              className={
                activeTab === "models"
                  ? "h-6 rounded-md bg-selection px-2.5 text-xs font-medium text-selection-foreground hover:bg-selection hover:text-selection-foreground"
                  : "h-6 rounded-md px-2.5 text-xs text-muted-foreground hover:text-foreground"
              }
              onClick={() => setActiveTab("models")}
            >
              {t("Models")}
            </Button>
          </div>
        </div>
        {activeTab === "agents" ? (
          <Button variant="ghost" size="icon-sm" className="rounded-md" onClick={refresh} disabled={loading} aria-label={t("Refresh agents")}>
            <RefreshCw className={loading ? "size-4 animate-spin motion-reduce:animate-none" : "size-4"} aria-hidden />
          </Button>
        ) : (
          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="rounded-md"
              onClick={refreshModels}
              disabled={modelsLoading}
              aria-label={t("Refresh model providers")}
            >
              <RefreshCw className={modelsLoading ? "size-4 animate-spin motion-reduce:animate-none" : "size-4"} aria-hidden />
            </Button>
            <Button type="button" size="sm" onClick={() => setCreateProviderOpen(true)}>
              <Plus className="size-3.5" aria-hidden />
              {t("Add provider")}
            </Button>
          </div>
        )}
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-6xl px-5 py-7 sm:px-8">
          {activeTab === "models" ? (
            <ModelProviderCards
              createOpen={createProviderOpen}
              onCreateOpenChange={setCreateProviderOpen}
              reloadTrigger={modelsRefreshVersion}
              onLoadingChange={setModelsLoading}
            />
          ) : loading ? (
            <div className="flex min-h-60 items-center justify-center gap-2 text-sm text-muted-foreground" role="status">
              <Spinner className="size-5" />
              {t("Loading...")}
            </div>
          ) : error ? (
            <div className="flex min-h-60 flex-col items-center justify-center gap-3 text-center" role="alert">
              <p className="text-sm font-medium">{t("Load failed")}</p>
              <p className="max-w-lg text-sm text-muted-foreground">{error}</p>
              <Button variant="outline" onClick={refresh}>{t("Retry")}</Button>
            </div>
          ) : !hasAgents ? (
            <Empty className="min-h-60">
              <EmptyMedia><Bot aria-hidden /></EmptyMedia>
              <EmptyTitle>{t("No agents yet")}</EmptyTitle>
            </Empty>
          ) : (
            <section className="space-y-3" aria-labelledby="agents-heading">
              <h2 id="agents-heading" className="flex items-center gap-2 text-xs font-medium tracking-wide text-muted-foreground">
                <span>{t("Agents")}</span>
                <Badge variant="secondary" className="rounded-md px-1.5 font-normal tabular-nums">
                  {allAgents.length}
                </Badge>
              </h2>
              <ul className={CARD_GRID_CLASS}>
                {allAgents.map((agent) => (
                  <li key={agent.id} className="h-full">
                    <AgentCard agent={agent} onUpdated={handleAgentUpdated} />
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      </div>
    </div>
  )
}
