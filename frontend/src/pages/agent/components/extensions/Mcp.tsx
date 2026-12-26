import { useEffect, useState } from "react"
import { Plug, RefreshCw } from "lucide-react"
import { toast } from "sonner"

import { getMcpSettings, saveMcpBinding, type McpBinding, type McpSettings } from "@/api/agent"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Checkbox } from "@/components/ui/checkbox"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Label } from "@/components/ui/label"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { SettingsExtensions } from "../SettingsExtensions"

export function Mcp({ isAdmin = false }: { isAdmin?: boolean }) {
  const { t } = useTranslation()
  const [settings, setSettings] = useState<McpSettings | null>(null)
  const [error, setError] = useState("")
  const [reload, setReload] = useState(0)
  const [preview, setPreview] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    setSettings(null)
    setError("")
    getMcpSettings(controller.signal).then((result) => {
      if (!controller.signal.aborted) setSettings(result)
    }).catch((cause: unknown) => {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : t("Request failed"))
    })
    return () => controller.abort()
  }, [reload, t])

  if (preview) return <SettingsExtensions kind="mcp" onExit={() => setPreview(false)} />
  if (error) return (
    <div role="alert" className="flex flex-wrap items-center justify-center gap-3 text-sm">
      <p>{error}</p>
      <Button variant="outline" onClick={() => setReload((value) => value + 1)}>{t("Retry")}</Button>
    </div>
  )
  if (!settings) return <div role="status" className="flex items-center justify-center gap-2 py-12 text-sm"><Spinner />{t("Loading...")}</div>

  if (!settings.servers.length) return (
    <Empty className="min-h-72 border-0">
      <EmptyHeader>
        <EmptyMedia variant="icon"><Plug aria-hidden /></EmptyMedia>
        <EmptyTitle>{t("No MCP servers enabled")}</EmptyTitle>
        <EmptyDescription>{t("Configure MCP_SERVERS on the server and restart the API and workers to assign servers here.")}</EmptyDescription>
      </EmptyHeader>
      <div className="flex flex-wrap justify-center gap-2">
        <Button variant="outline" onClick={() => setReload((value) => value + 1)}><RefreshCw aria-hidden />{t("Refresh")}</Button>
        <Button variant="ghost" onClick={() => setPreview(true)}>{t("Explore local preview")}</Button>
      </div>
    </Empty>
  )

  return (
    <section className="space-y-4">
      <header className="space-y-1">
        <h2 className="text-sm font-medium">{t("MCP servers")}</h2>
        <p className="text-xs text-muted-foreground">
          {t(isAdmin ? "Choose which servers each agent can use in new sessions." : "Only administrators can change MCP assignments.")}
        </p>
      </header>
      <div className="flex flex-wrap gap-2">
        {settings.servers.map((server) => <Badge key={server} variant="secondary">{server}</Badge>)}
      </div>
      {!settings.agents.length && <p className="text-sm text-muted-foreground">{t("No agents yet")}</p>}
      <div className="grid gap-4 md:grid-cols-2">
        {settings.agents.map((agent) => (
          <BindingCard key={agent.id} agent={agent} servers={settings.servers} isAdmin={isAdmin} />
        ))}
      </div>
    </section>
  )
}

function BindingCard({ agent, servers, isAdmin }: { agent: McpBinding; servers: string[]; isAdmin: boolean }) {
  const { t } = useTranslation()
  const [saved, setSaved] = useState(agent.mcps)
  const [all, setAll] = useState(saved.length === 0)
  const [selected, setSelected] = useState(saved)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState("")
  const missing = selected.filter((name) => !servers.includes(name))
  const valid = all || (selected.length > 0 && missing.length === 0)
  const changed = all ? saved.length > 0 : saved.length !== selected.length || selected.some((item) => !saved.includes(item))

  async function save() {
    if (!isAdmin || !valid || !changed || saving) return
    setError("")
    setSaving(true)
    try {
      const updated = await saveMcpBinding(agent.id, all ? null : selected)
      setSaved(updated)
      setSelected(updated)
      setAll(!updated.length)
      toast.success(t("Saved"))
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Request failed"))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card className="min-w-0 gap-3 p-4">
      <h3 className="truncate text-sm font-medium">{agent.name}</h3>
      {isAdmin ? (
        <>
          <Label className="flex items-center gap-2 text-sm">
            <Checkbox checked={all} onCheckedChange={setAll} disabled={saving} />
            {t("All configured servers")}
          </Label>
          {!all && (
            <div className="grid gap-2 border-t pt-3 sm:grid-cols-2">
              {[...servers, ...missing].map((name) => (
                <Label key={name} className="flex items-center gap-2 text-xs">
                  <Checkbox disabled={saving} checked={selected.includes(name)}
                    onCheckedChange={(checked) => setSelected((items) =>
                      checked ? [...items, name] : items.filter((item) => item !== name)
                    )} />
                  <span className="break-all">{name}</span>
                  {missing.includes(name) && <Badge variant="outline">{t("Unavailable")}</Badge>}
                </Label>
              ))}
            </div>
          )}
          {!valid && <p className="text-xs text-muted-foreground">{t("Choose at least one enabled server and remove unavailable ones.")}</p>}
          {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
          <Button size="sm" className="mt-auto self-end" disabled={!changed || !valid || saving} onClick={() => void save()}>
            {saving && <Spinner />}{t("Save changes")}
          </Button>
        </>
      ) : (
        <p className="break-words text-sm text-muted-foreground">{all ? t("All configured servers") : saved.join(" · ")}</p>
      )}
    </Card>
  )
}
