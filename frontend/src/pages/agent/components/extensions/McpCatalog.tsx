import { type ReactNode, useEffect, useState } from "react"
import { Bot, ChevronRight, Copy, LockKeyhole, Plug, RefreshCw, Search, Wrench, X } from "lucide-react"
import { toast } from "sonner"

import { getMcpCatalog, type McpCatalogServer, type McpCatalogSnapshot } from "@/api/mcp-catalog"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@/components/ui/input-group"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { cn } from "@/lib/utils"
import { SettingsExtensions } from "../SettingsExtensions"
import { Mcp } from "./Mcp"
import { PersonalMcpList } from "./PersonalMcpList"

const transports = { streamable_http: "Streamable HTTP", sse: "SSE", websocket: "WebSocket" }
const views = [
  { key: "servers", label: "By server", icon: Plug },
  { key: "agents", label: "By agent", icon: Bot },
  { key: "personal", label: "My connections", icon: LockKeyhole },
] as const

export function McpCatalog({ isAdmin = false }: { isAdmin?: boolean }) {
  const { t } = useTranslation()
  const [view, setView] = useState<(typeof views)[number]["key"]>(() =>
    new URLSearchParams(window.location.search).get("personal") === "1" ? "personal" : "servers")
  const [search, setSearch] = useState("")

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-1" role="group" aria-label={t("MCP servers")}>
        {views.map(({ key, label, icon: Icon }) => (
          <Button key={key} variant="ghost" aria-pressed={view === key} onClick={() => setView(key)}
            className={cn("px-3 text-xs text-muted-foreground", view === key && "bg-secondary text-secondary-foreground")}>
            <Icon aria-hidden />{t(label)}
          </Button>
        ))}
      </div>
      {view === "personal" ? <PersonalMcpList /> : view === "agents" ? <Mcp isAdmin={isAdmin} /> : <ServerList search={search} onSearch={setSearch} />}
    </div>
  )
}

function CatalogSearch({ label, placeholder = label, value, onChange }: {
  label: string
  placeholder?: string
  value: string
  onChange: (value: string) => void
}) {
  const { t } = useTranslation()
  return (
    <InputGroup className="max-w-[280px] flex-[1_1_150px]">
      <InputGroupAddon><Search className="size-3.5" aria-hidden /></InputGroupAddon>
      <InputGroupInput aria-label={label} placeholder={placeholder} value={value} onChange={(event) => onChange(event.target.value)} />
      {value && (
        <InputGroupAddon align="inline-end">
          <InputGroupButton size="icon-xs" aria-label={t("Clear search")} onClick={() => onChange("")}>
            <X aria-hidden />
          </InputGroupButton>
        </InputGroupAddon>
      )}
    </InputGroup>
  )
}

function ServerList({ search, onSearch }: { search: string; onSearch: (value: string) => void }) {
  const { t, i18n } = useTranslation()
  const [catalog, setCatalog] = useState<McpCatalogSnapshot | null>(null)
  const [isLoading, setIsLoading] = useState(true)
  const [hasError, setHasError] = useState(false)
  const [isPreview, setIsPreview] = useState(false)
  const [version, setVersion] = useState(0)
  const refresh = () => setVersion((value) => value + 1)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setIsLoading(true)
    setHasError(false)
    getMcpCatalog(signal).then((snapshot) => {
      if (!signal.aborted) setCatalog(snapshot)
    }).catch(() => {
      if (!signal.aborted) setHasError(true)
    }).finally(() => {
      if (!signal.aborted) setIsLoading(false)
    })
    return () => controller.abort()
  }, [version])

  if (isPreview) return <SettingsExtensions kind="mcp" onExit={() => setIsPreview(false)} />

  const query = search.trim().toLowerCase()
  const results = catalog?.servers.filter((server) => !query || [
    server.name, server.transport && transports[server.transport], ...server.tools,
    ...server.agents.flatMap((agent) => [agent.id, agent.name]),
  ].some((text) => text?.toLowerCase().includes(query)))
    .sort((a, b) => a.name.localeCompare(b.name, i18n.language, { numeric: true, sensitivity: "base" })) ?? []
  const refreshButton = (
    <Button variant="outline" size="icon" aria-label={t("Refresh MCP services")} disabled={isLoading} onClick={refresh}>
      <RefreshCw className={cn("size-3.5", isLoading && "animate-spin motion-reduce:animate-none")} aria-hidden />
    </Button>
  )
  const discoveredAt = catalog?.discovered_at ? new Date(catalog.discovered_at).toLocaleString(i18n.language) : null

  return (
    <section aria-label={t("MCP servers")} aria-busy={isLoading} className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <CatalogSearch label={t("Search MCP services")} placeholder={t("Search servers, tools or agents")}
          value={search} onChange={onSearch} />
        <div className="ml-auto flex items-center gap-3 text-xs text-muted-foreground">
          {!!catalog?.servers.length && !hasError && (
            <span>{discoveredAt ? t("Last discovery {{time}}", { time: discoveredAt }) : t("No discovery record")}</span>
          )}
          {refreshButton}
        </div>
      </div>
      {hasError ? (
        <div role="alert" className="flex min-h-60 flex-col items-center justify-center gap-3 text-sm">
          {t("Load failed")}<Button variant="outline" onClick={refresh}>{t("Retry")}</Button>
        </div>
      ) : !catalog ? (
        <div role="status" className="flex min-h-60 items-center justify-center gap-2 text-sm text-muted-foreground">
          <Spinner className="motion-reduce:animate-none" />{t("Loading...")}
        </div>
      ) : !catalog.servers.length ? (
        <Empty className="min-h-60 border-0">
          <EmptyHeader>
            <EmptyMedia variant="icon"><Plug aria-hidden /></EmptyMedia>
            <EmptyTitle>{t("No MCP servers enabled")}</EmptyTitle>
            <EmptyDescription>{t("Configure MCP_SERVERS on the server and restart the API and workers to assign servers here.")}</EmptyDescription>
          </EmptyHeader>
          <Button variant="ghost" onClick={() => setIsPreview(true)}>{t("Explore local preview")}</Button>
        </Empty>
      ) : !results.length ? (
        <Empty className="min-h-60">
          <EmptyTitle>{t("No matching MCP services")}</EmptyTitle>
          <Button variant="outline" onClick={() => onSearch("")}>{t("Clear filters")}</Button>
        </Empty>
      ) : (
        <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,320px),1fr))] gap-4">
          {results.map((server) => (
            <li key={server.name} className="min-w-0">
              <ServerCard server={server} discoveredAt={discoveredAt} refreshButton={refreshButton} />
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function ServerCard({ server, discoveredAt, refreshButton }: {
  server: McpCatalogServer
  discoveredAt: string | null
  refreshButton: ReactNode
}) {
  const { t } = useTranslation()
  const transport = server.transport ? transports[server.transport] : t("Unavailable")
  const status = !discoveredAt ? t("No discovery record")
    : server.discovery_failed ? t("Discovery error")
    : t(server.tools.length === 1 ? "1 tool" : "{{count}} tools", { count: server.tools.length })
  return (
    <Dialog>
      <Card className="relative h-full cursor-pointer gap-3 p-4 hover:border-input hover:bg-muted">
        <div className="flex items-center gap-3">
          <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-secondary text-secondary-foreground">
            <Plug className="size-4" aria-hidden />
          </span>
          <div className="min-w-0 flex-1">
            <h3 className="truncate text-sm font-semibold">{server.name}</h3>
            <p className="text-xs text-muted-foreground">{transport}</p>
          </div>
          <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
        </div>
        <div className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
          <Bot className="size-4 shrink-0" aria-hidden />
          <span className="flex-1 truncate">{server.agents.map((agent) => agent.name).join(", ") || t("No agents assigned")}</span>
          <Badge variant={server.discovery_failed ? "destructive" : "default"}><Wrench aria-hidden />{status}</Badge>
        </div>
        <DialogTrigger render={<Button variant="ghost" aria-label={server.name}
          className="absolute inset-0 h-full w-full border-0 p-0 hover:bg-transparent focus-visible:ring-inset" />} />
      </Card>
      <DialogContent className="flex max-h-[90dvh] w-[calc(100vw-24px)] max-w-[620px] flex-col gap-5 overflow-y-auto">
        <DialogHeader className="pr-7">
          <DialogTitle className="break-all text-base">{server.name}</DialogTitle>
          <DialogDescription className="flex items-center gap-2 text-xs">
            <Badge variant="secondary">{transport}</Badge>
            <LockKeyhole aria-hidden className="size-3.5 shrink-0" />{t("Connections are managed on the server.")}
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-medium">{t("Tools")}</h3>
            {refreshButton}
          </div>
          <div className="text-xs text-muted-foreground">
            <p>{discoveredAt ? t("Last discovery {{time}}", { time: discoveredAt }) : t("No discovery record")}</p>
            <p>{t("Refreshing reads the latest report without connecting to the service.")}</p>
          </div>
          {server.discovery_failed && <p className="text-xs text-destructive">{t("Discovery error")}</p>}
          {server.tools.length ? <ToolList tools={server.tools} /> : discoveredAt && !server.discovery_failed && (
            <p className="text-sm text-muted-foreground">{t("No tools discovered")}</p>
          )}
        </div>
        <div className="space-y-2">
          <h3 className="text-sm font-medium">{t("Agent assignments")}</h3>
          {server.agents.length ? (
            <ul className="divide-y">
              {server.agents.map((agent) => (
                <li key={agent.id} className="flex flex-wrap items-center gap-2 py-2">
                  <div className="min-w-0 flex-1 basis-36">
                    <p className="break-all">{agent.name}</p>
                    <p className="font-mono text-xs break-all text-muted-foreground">{agent.id}</p>
                  </div>
                  {!agent.enabled && <Badge>{t("Disabled")}</Badge>}
                  <Badge variant="outline">{t(agent.all_servers ? "All configured servers" : "Selected servers")}</Badge>
                </li>
              ))}
            </ul>
          ) : <p className="text-sm text-muted-foreground">{t("No agents assigned")}</p>}
        </div>
      </DialogContent>
    </Dialog>
  )
}

function ToolList({ tools }: { tools: string[] }) {
  const { t } = useTranslation()
  const [search, setSearch] = useState("")
  const filtered = tools.filter((name) => name.toLowerCase().includes(search.trim().toLowerCase()))

  async function copyToolName(name: string) {
    try {
      await navigator.clipboard.writeText(name)
      toast.success(t("Tool name copied"))
    } catch {
      toast.error(t("Unable to copy tool name"))
    }
  }

  return (
    <>
      <CatalogSearch label={t("Search tools")} value={search} onChange={setSearch} />
      {filtered.length ? (
        <ul className="max-h-52 divide-y overflow-y-auto" aria-label={t("Tools")}>
          {filtered.map((name) => (
            <li key={name} className="flex items-center justify-between gap-2 py-1">
              <code className="text-xs break-all">{name}</code>
              <Button variant="ghost" size="icon-sm" aria-label={t("Copy tool name {{name}}", { name })} onClick={() => void copyToolName(name)}>
                <Copy aria-hidden className="size-3.5" />
              </Button>
            </li>
          ))}
        </ul>
      ) : <p className="text-sm text-muted-foreground">{t("No matching tools")}</p>}
    </>
  )
}
