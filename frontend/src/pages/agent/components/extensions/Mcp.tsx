import { useEffect, useLayoutEffect, useState } from "react"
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

type McpProps = {
  isAdmin?: boolean
  agentId?: string
  disabled?: boolean
  onSavingChange?: (saving: boolean) => void
  onDirtyChange?: (dirty: boolean) => void
}

export function Mcp({ isAdmin = false, agentId, disabled, onSavingChange, onDirtyChange }: McpProps) {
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
      <Button type="button" variant="outline" onClick={() => setReload((value) => value + 1)}>{t("Retry")}</Button>
    </div>
  )
  if (!settings) return <div role="status" className="flex items-center justify-center gap-2 py-12 text-sm"><Spinner />{t("Loading...")}</div>

  if (agentId) {
    const agent = settings.agents.find((item) => item.id === agentId)
    if (!agent) return <p role="alert" className="text-sm text-destructive">{t("This agent is unavailable.")}</p>
    if (!settings.servers.length) {
      return <p className="text-sm text-muted-foreground">{t("No MCP servers enabled")}</p>
    }
    return (
      <BindingCard
        key={agent.id}
        agent={agent}
        servers={settings.servers}
        isAdmin={isAdmin}
        inline
        disabled={disabled}
        onSavingChange={onSavingChange}
        onDirtyChange={onDirtyChange}
      />
    )
  }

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

function BindingCard({
  agent, servers, isAdmin, inline, disabled, onSavingChange, onDirtyChange,
}: {
  agent: McpBinding
  servers: string[]
  isAdmin: boolean
  inline?: boolean
  disabled?: boolean
  onSavingChange?: (saving: boolean) => void
  onDirtyChange?: (dirty: boolean) => void
}) {
  const { t } = useTranslation()
  const [saved, setSaved] = useState(agent.mcps)
  const [all, setAll] = useState(saved.length === 0)
  const [selected, setSelected] = useState(saved)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState("")
  const missing = selected.filter((name) => !servers.includes(name))
  const valid = all || (selected.length > 0 && missing.length === 0)
  const changed = all !== (saved.length === 0) || (!all && (
    saved.length !== selected.length || selected.some((item) => !saved.includes(item))
  ))

  // 在下一次键盘事件前同步父对话框，避免勾选后立刻按 Esc 时丢失草稿。
  useLayoutEffect(() => {
    onDirtyChange?.(changed)
  }, [changed, onDirtyChange])

  function reset() {
    setSelected(saved)
    setAll(!saved.length)
    setError("")
  }

  async function save() {
    if (!isAdmin || !valid || !changed || saving || disabled) return
    setError("")
    setSaving(true)
    onSavingChange?.(true)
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
      onSavingChange?.(false)
    }
  }

  return (
    <Card className="min-w-0 gap-3 p-4">
      <h3 className="truncate text-sm font-medium">{inline ? t("MCP servers") : agent.name}</h3>
      {inline && <p className="text-xs text-muted-foreground">{t("Choose which servers each agent can use in new sessions.")}</p>}
      {isAdmin ? (
        <>
          <Label className="flex items-center gap-2 text-sm">
            <Checkbox checked={all} onCheckedChange={setAll} disabled={saving || disabled} />
            {t("All configured servers")}
          </Label>
          {!all && (
            <div className="grid gap-2 border-t pt-3 sm:grid-cols-2">
              {[...servers, ...missing].map((name) => (
                <Label key={name} className="flex items-center gap-2 text-xs">
                  <Checkbox disabled={saving || disabled} checked={selected.includes(name)}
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
          <div className="mt-auto flex flex-wrap justify-end gap-2">
            {inline && changed && (
              <Button type="button" size="sm" variant="outline" disabled={saving || disabled} onClick={reset}>
                {t("Revert MCP changes")}
              </Button>
            )}
            <Button type="button" size="sm" disabled={!changed || !valid || saving || disabled} onClick={() => void save()}>
              {saving && <Spinner />}{t(inline ? "Save MCP settings" : "Save changes")}
            </Button>
          </div>
        </>
      ) : (
        <p className="break-words text-sm text-muted-foreground">{all ? t("All configured servers") : saved.join(" · ")}</p>
      )}
    </Card>
  )
}
