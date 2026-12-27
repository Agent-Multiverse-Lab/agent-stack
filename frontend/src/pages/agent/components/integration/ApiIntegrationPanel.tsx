import { useEffect, useState } from "react"
import { AppWindow, KeyRound, Plus, RefreshCw, UserPlus } from "lucide-react"

import { apiApps, type ApiApp } from "@/api/api-apps"
import { Button } from "@/components/ui/button"
import { Empty, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { useTranslation } from "@/i18n"
import type { Agent } from "@/types/agent"

import { AppActionDialog, type AppAction } from "./AppActionDialog"
import { AppApiExample } from "./AppApiExample"

type Props = {
  agents: Agent[]
  agentError: string
  loadingAgents: boolean
  refreshAgents: () => void
}

function validKeys(app: ApiApp) {
  return app.enabled ? app.keys.filter(key => key.valid).length : 0
}

export function ApiIntegrationPanel({ agents, agentError, loadingAgents, refreshAgents }: Props) {
  const { t } = useTranslation()
  const [apps, setApps] = useState<ApiApp[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [version, setVersion] = useState(0)
  const [selected, setSelected] = useState("")
  const [action, setAction] = useState<AppAction | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError("")
    apiApps.list(controller.signal).then(items => {
      if (!controller.signal.aborted) setApps(items)
    }).catch(cause => {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : t("Request failed"))
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [version, t])

  function refresh() {
    refreshAgents()
    setVersion(value => value + 1)
  }

  const current = apps.find(app => app.id === selected) ?? apps[0]
  const publicAgents = agents.filter(agent => agent.enabled && !agent.internal_only)
  const totals = [
    [t("Connected apps"), apps.length],
    [t("Valid API keys"), apps.reduce((sum, app) => sum + validKeys(app), 0)],
    [t("End users"), apps.reduce((sum, app) => sum + app.users.length, 0)],
    [t("Total inputs"), apps.reduce((sum, app) => sum + app.input_count, 0)],
  ] as const

  return (
    <div className="space-y-6 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mr-auto font-semibold">{t("Apps and access")}</h2>
        <Button type="button" variant="outline" size="icon" aria-label={t("Refresh")} disabled={loading || loadingAgents} onClick={refresh}>
          <RefreshCw aria-hidden />
        </Button>
        <Button type="button" onClick={() => setAction({ kind: "create" })} disabled={loading || loadingAgents || !publicAgents.length || !!agentError || !!error}>
          <Plus />{t("New app")}
        </Button>
      </div>
      {agentError ? <p role="alert" className="text-destructive">{agentError}</p> : !loadingAgents && !publicAgents.length && (
        <p className="text-muted-foreground">{t("Enable a public agent before creating an app.")}</p>
      )}
      {loading ? (
        <div role="status" className="flex items-center justify-center gap-2 py-10"><Spinner />{t("Loading...")}</div>
      ) : error ? (
        <div role="alert" className="flex items-center gap-3 text-destructive">
          {error}<Button type="button" variant="outline" onClick={refresh}>{t("Retry")}</Button>
        </div>
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-4 rounded-lg bg-muted p-4 sm:grid-cols-4">
            {totals.map(([label, value]) => (
              <div key={label}>
                <dt className="text-xs text-muted-foreground">{label}</dt>
                <dd className="mt-1 text-xl font-semibold tabular-nums">{value}</dd>
              </div>
            ))}
          </dl>
          {!current ? (
            <Empty><EmptyTitle>{t("No apps yet")}</EmptyTitle></Empty>
          ) : (
            <div className="grid min-w-0 gap-5 xl:grid-cols-[minmax(200px,280px)_minmax(0,1fr)]">
              <div className="space-y-1" role="group" aria-label={t("Connected apps")}>
                {apps.map(app => (
                  <Button key={app.id} type="button" aria-pressed={app.id === current.id}
                    variant={app.id === current.id ? "secondary" : "ghost"} onClick={() => setSelected(app.id)}
                    className="h-auto w-full items-start justify-start gap-2 px-3 py-3 text-left whitespace-normal">
                    <AppWindow aria-hidden className="mt-0.5" />
                    <span className="min-w-0">
                      <span className="block truncate font-medium">{app.name}</span>
                      <span className="block text-xs text-muted-foreground">
                        {app.enabled ? t("{{keys}} keys · {{users}} users · {{inputs}} inputs", {
                          keys: validKeys(app), users: app.users.length, inputs: app.input_count,
                        }) : t("Disabled")}
                      </span>
                    </span>
                  </Button>
                ))}
              </div>
              <AppAccess key={current.id} app={current} onAction={setAction} />
            </div>
          )}
        </>
      )}
      <AppApiExample />
      {action && (
        <AppActionDialog action={action} agents={publicAgents} onClose={() => setAction(null)}
          onChange={id => { setSelected(id); setVersion(value => value + 1) }} />
      )}
    </div>
  )
}

function AppAccess({ app, onAction }: { app: ApiApp; onAction: (action: AppAction) => void }) {
  const { t } = useTranslation()
  const [query, setQuery] = useState("")
  const users = app.users.filter(user => user.external_id.toLowerCase().includes(query.trim().toLowerCase()))

  return (
    <section className="min-w-0 space-y-5">
      <div>
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="mr-auto font-semibold break-all">{app.name}</h3>
          <Button type="button" variant="ghost" onClick={() => onAction({ kind: "rename", app })}>{t("Rename")}</Button>
          <Button type="button" variant="outline" onClick={() => onAction({ kind: "toggle", app })}>{t(app.enabled ? "Disable app" : "Enable app")}</Button>
        </div>
        <p className="mt-1 text-xs break-all text-muted-foreground">APP ID · {app.id}</p>
        <p className="mt-1 break-all">{app.agent_id} · {app.model_spec}</p>
        {!app.enabled && <p className="mt-2 text-muted-foreground">{t("All calls to this app are blocked.")}</p>}
      </div>
      <section className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h4 className="font-medium">{t("App keys")}</h4>
          <Button type="button" variant="outline" disabled={!app.enabled} onClick={() => onAction({ kind: "issue", app })}>
            <KeyRound />{t("Create app key")}
          </Button>
        </div>
        {app.keys.length === 0 ? <p className="text-muted-foreground">{t("No app keys yet")}</p> : (
          <Table>
            <TableHeader><TableRow>
              <TableHead>{t("Name")}</TableHead><TableHead>{t("Status")}</TableHead>
              <TableHead>{t("Expires")}</TableHead><TableHead className="text-right">{t("Actions")}</TableHead>
            </TableRow></TableHeader>
            <TableBody>
              {app.keys.map(key => (
                <TableRow key={key.id}>
                  <TableCell className="break-all">{key.name}<code className="ml-2 text-xs text-muted-foreground">…{key.suffix}</code></TableCell>
                  <TableCell>{t(key.revoked_at ? "Revoked" : !key.valid ? "Expired" : app.enabled ? "Active" : "Disabled")}</TableCell>
                  <TableCell>{key.expires_at ? new Date(key.expires_at).toLocaleString() : t("No expiry")}</TableCell>
                  <TableCell>
                    {key.valid && (
                      <div className="flex justify-end gap-2">
                        <Button type="button" variant="outline" size="sm" disabled={!app.enabled}
                          onClick={() => onAction({ kind: "rotate", app, key })}>{t("Rotate")}</Button>
                        <Button type="button" variant="destructive" size="sm"
                          onClick={() => onAction({ kind: "revoke", app, key })}>{t("Revoke")}</Button>
                      </div>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </section>
      <section className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <h4 className="mr-auto font-medium">{t("End users")}</h4>
          {app.users.length > 0 && (
            <Input value={query} className="max-w-48" onChange={e => setQuery(e.target.value)}
              aria-label={t("Find end user")} placeholder={t("Find end user")} />
          )}
          <Button type="button" variant="outline" onClick={() => onAction({ kind: "register", app })}>
            <UserPlus />{t("Register end user")}
          </Button>
        </div>
        {users.length === 0 ? <p className="text-muted-foreground">{t(app.users.length ? "No matching users" : "Register a user before calling this app.")}</p> : (
          <Table>
            <TableHeader><TableRow>
              <TableHead>{t("End user ID")}</TableHead><TableHead>{t("Status")}</TableHead>
              <TableHead>{t("Total inputs")}</TableHead><TableHead className="text-right">{t("Actions")}</TableHead>
            </TableRow></TableHeader>
            <TableBody>
              {users.map(user => (
                <TableRow key={user.id}>
                  <TableCell className="font-mono break-all">{user.external_id}</TableCell>
                  <TableCell>{t(user.enabled ? "Active" : "Disabled")}</TableCell>
                  <TableCell>{user.input_count}</TableCell>
                  <TableCell className="text-right">
                    <Button type="button" variant="outline" size="sm" onClick={() => onAction({ kind: "user", app, user })}>
                      {t(user.enabled ? "Disable" : "Enable")}
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </section>
    </section>
  )
}
