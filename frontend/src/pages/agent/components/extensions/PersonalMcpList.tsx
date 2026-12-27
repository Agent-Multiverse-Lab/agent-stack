import { useEffect, useRef, useState } from "react"
import { LockKeyhole, Plus, RefreshCw } from "lucide-react"
import { useSearchParams } from "react-router"

import { createPersonalMcpApi, type PersonalCatalog, type PersonalMcp } from "@/api/personal-mcp"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { McpConnectionControls } from "./McpConnectionControls"
import { McpFormModal } from "./McpFormModal"

export function PersonalMcpList() {
  const { t } = useTranslation()
  const [api] = useState(createPersonalMcpApi)
  const [catalog, setCatalog] = useState<PersonalCatalog | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(false)
  const [authError, setAuthError] = useState(false)
  const [version, setVersion] = useState(0)
  const [editing, setEditing] = useState<PersonalMcp | "new" | null>(null)
  const [params, setParams] = useSearchParams()
  const callback = useRef<Promise<PersonalMcp> | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setLoading(true)
    setLoadError(false)

    async function load() {
      if (params.get("personal") === "1" && (params.has("code") || params.has("error") || params.has("state"))) {
        // 先从浏览器地址移除一次性授权码，重复执行的 effect 共用同一次兑换。
        callback.current ??= api.complete(params)
        setParams({ tab: "mcp", personal: "1" }, { replace: true })
      }
      if (callback.current) {
        try {
          await callback.current
        } catch {
          if (!signal.aborted) setAuthError(true)
        }
        if (!signal.aborted) callback.current = null
      }
      if (signal.aborted) return
      try {
        const snapshot = await api.list(signal)
        if (!signal.aborted) setCatalog(snapshot)
      } catch {
        if (!signal.aborted) setLoadError(true)
      } finally {
        if (!signal.aborted) setLoading(false)
      }
    }
    void load()
    return () => controller.abort()
  }, [api, params, setParams, version])

  function refresh() {
    setAuthError(false)
    setVersion((value) => value + 1)
  }

  function replace(slug: string, updated?: PersonalMcp) {
    setCatalog((current) => {
      if (!current) return null
      const servers = current.servers.filter((row) => row.slug !== slug)
      if (updated) servers.push(updated)
      return { ...current, servers: servers.sort((a, b) => a.slug.localeCompare(b.slug)) }
    })
    setAuthError(false)
  }

  const available = catalog && Object.keys(catalog.endpoints).length > 0
  return (
    <section aria-label={t("My connections")} aria-busy={loading} className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <p className="flex-1 basis-64 text-sm text-muted-foreground">
          {t("Enabled services are available to your agents that use all servers. Agents with a fixed selection keep that selection.")}
        </p>
        <Button variant="outline" size="icon" aria-label={t("Refresh MCP services")} disabled={loading} onClick={refresh}>
          <RefreshCw aria-hidden />
        </Button>
        <Button disabled={loading || !available || loadError} onClick={() => setEditing("new")}><Plus aria-hidden />{t("Add personal MCP")}</Button>
      </div>
      {authError && <p className="text-sm text-destructive" role="alert">{t("Authorization was not completed. Authorize again to retry.")}</p>}
      {loading ? (
        <div role="status" className="flex min-h-36 items-center justify-center gap-2 text-sm"><Spinner />{t("Loading...")}</div>
      ) : loadError || !catalog ? (
        <div role="alert" className="flex items-center justify-center gap-3 text-sm">
          {t("Load failed")}<Button variant="outline" onClick={refresh}>{t("Retry")}</Button>
        </div>
      ) : (
        <>
          {!available && <p role="status" className="text-sm text-muted-foreground">{t("No approved endpoints. Ask an administrator to configure MCP_PERSONAL_ENDPOINTS.")}</p>}
          {catalog.servers.length ? (
            <ul className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,370px),1fr))] gap-4">
              {catalog.servers.map((server) => (
                <li key={server.slug} className="min-w-0">
                  <McpConnectionControls server={server} api={api} onEdit={() => setEditing(server)}
                    isApproved={!!catalog.endpoints[server.url]?.includes(server.transport) &&
                      (server.auth_mode !== "oauth" || catalog.endpoints[server.url].includes("oauth"))}
                    onChange={(updated) => replace(server.slug, updated)} />
                </li>
              ))}
            </ul>
          ) : (
            <Empty className="min-h-48 border-0">
              <EmptyHeader>
                <EmptyMedia variant="icon"><LockKeyhole aria-hidden /></EmptyMedia>
                <EmptyTitle>{t("No personal connections")}</EmptyTitle>
                <EmptyDescription>{t("Choose an approved server, configure your credentials and test the connection.")}</EmptyDescription>
              </EmptyHeader>
            </Empty>
          )}
          {editing && (
            <McpFormModal server={editing === "new" ? undefined : editing} endpoints={catalog.endpoints} api={api}
              onClose={() => setEditing(null)} onSaved={(row) => { replace(row.slug, row); setEditing(null) }} />
          )}
        </>
      )}
    </section>
  )
}
