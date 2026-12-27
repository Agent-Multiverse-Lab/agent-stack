import { useState } from "react"
import { KeyRound, Pencil, Plug, Trash2, Zap } from "lucide-react"

import { mcpError, type PersonalMcp, type PersonalMcpApi } from "@/api/personal-mcp"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"

interface Props {
  server: PersonalMcp
  isApproved: boolean
  api: PersonalMcpApi
  onEdit: () => void
  onChange: (updated?: PersonalMcp) => void
}

const statuses = {
  untested: "Connection not tested",
  connected: "Connection verified",
  failed: "Connection failed. Check the endpoint and retry.",
  reconnect_required: "Authorization required. Replace the credential or authorize again.",
}

export function McpConnectionControls({ server, api, onEdit, onChange, isApproved }: Props) {
  const { t, i18n } = useTranslation()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [confirmation, setConfirmation] = useState<"disconnect" | "delete" | null>(null)
  const oauth = server.auth_mode === "oauth"
  const ready = server.auth_mode === "none" || server.credential_set
  const failed = !isApproved || server.status === "failed" || server.status === "reconnect_required"
  const auth = oauth ? "OAuth" : server.auth_mode === "api_key" ? server.api_key_header :
    server.auth_mode === "bearer" ? t("Bearer token") : t("None")

  async function perform(action: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError("")
    try {
      await action()
    } catch (cause) {
      setError(mcpError(cause))
    } finally {
      setConfirmation(null)
      setBusy(false)
    }
  }

  function confirm() {
    void perform(async () => {
      if (confirmation === "delete") {
        await api.remove(server)
        onChange()
      } else if (confirmation === "disconnect") {
        onChange(await api.control(server, "disconnect"))
      }
    })
  }

  return (
    <Card className="h-full gap-3 p-4" aria-busy={busy}>
      <div className="flex items-start gap-3">
        <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-secondary text-secondary-foreground">
          <Plug className="size-4" aria-hidden />
        </span>
        <div className="min-w-0 flex-1">
          <h3 className="break-all font-semibold">{server.name}</h3>
          <p className="break-all font-mono text-xs text-muted-foreground">pmcp-{server.slug}</p>
        </div>
        <Badge variant={server.enabled ? "default" : "secondary"}>{t(server.enabled ? "Enabled" : "Disabled")}</Badge>
      </div>
      {server.description && <p className="break-words">{server.description}</p>}
      <div className="space-y-1 break-all text-xs text-muted-foreground">
        <p>{server.url}</p>
        <p>{server.transport === "sse" ? "SSE" : "Streamable HTTP"} · {auth}
          {server.credential_set && <> · {t(oauth ? "Authorized" : "Credential saved")}</>}
        </p>
        {!!Object.keys(server.variables).length && <p>{t("Private variables")} · {Object.keys(server.variables).join(", ")}</p>}
      </div>
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span role={failed ? "alert" : "status"} className={failed ? "text-destructive" : "text-muted-foreground"}>
          {t(isApproved ? statuses[server.status] : "Endpoint unavailable. Edit the connection or disconnect.")}
        </span>
        {server.checked_at && <time dateTime={server.checked_at} className="text-muted-foreground">{new Date(server.checked_at).toLocaleString(i18n.language)}</time>}
      </div>
      {isApproved && server.status === "connected" && (server.tools.length ? (
        <ul className="flex max-h-28 flex-wrap gap-1 overflow-auto" aria-label={t("Tools")}>
          {server.tools.map((tool) => <li key={tool}><code className="break-all rounded bg-muted px-1.5 py-0.5 text-xs">{tool}</code></li>)}
        </ul>
      ) : <p className="text-xs text-muted-foreground">{t("No tools discovered")}</p>)}
      <div className="mt-auto flex flex-wrap items-center gap-2">
        {busy && <Spinner />}
        {isApproved && oauth && (
          <Button variant="outline" disabled={busy} onClick={() => void perform(() => api.authorize(server))}>
            <KeyRound aria-hidden />{t(ready ? "Reauthorize" : "Authorize")}
          </Button>
        )}
        {isApproved && !oauth && !ready && <Button disabled={busy} onClick={onEdit}><KeyRound aria-hidden />{t("Set credential")}</Button>}
        {isApproved && ready && (
          <Button variant="outline" disabled={busy} onClick={() => void perform(async () => onChange(await api.check(server)))}>
            <Zap aria-hidden />{t(failed ? "Retry connection" : "Test connection")}
          </Button>
        )}
        {(server.enabled || (isApproved && server.status === "connected")) && (
          <Button disabled={busy} variant={server.enabled ? "secondary" : "default"}
            onClick={() => void perform(async () => onChange(await api.control(server, server.enabled ? "disable" : "enable")))}>
            {t(server.enabled ? "Disable" : "Enable")}
          </Button>
        )}
        <Button disabled={busy} variant="ghost" onClick={onEdit}><Pencil aria-hidden />{t("Edit")}</Button>
        {(server.credential_set || Object.keys(server.variables).length > 0 || oauth || server.enabled) && (
          <Button disabled={busy} variant="ghost" onClick={() => setConfirmation("disconnect")}>{t("Disconnect")}</Button>
        )}
        <Button disabled={busy} variant="destructive" size="icon" className="ml-auto" aria-label={t("Delete {{name}}?", { name: server.name })}
          onClick={() => setConfirmation("delete")}><Trash2 aria-hidden /></Button>
      </div>
      {error && <p className="text-xs text-destructive" role="alert">{t(error)}</p>}
      <Dialog open={!!confirmation} onOpenChange={(open) => { if (!open && !busy) setConfirmation(null) }}>
        <DialogContent showCloseButton={!busy}>
          <DialogHeader>
            <DialogTitle>{t(confirmation === "delete" ? "Delete {{name}}?" : "Disconnect {{name}}?", { name: server.name })}</DialogTitle>
            <DialogDescription>{t(confirmation === "delete"
              ? "This deletes the service, credentials and variables from your account."
              : "This disables the service and removes your saved credentials and variables.")}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" disabled={busy} onClick={() => setConfirmation(null)}>{t("Cancel")}</Button>
            <Button variant="destructive" disabled={busy} onClick={confirm}>{t(confirmation === "delete" ? "Delete" : "Disconnect")}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  )
}
