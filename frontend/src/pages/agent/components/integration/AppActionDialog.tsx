import { useEffect, useState, type FormEvent } from "react"

import { apiApps, type ApiApp, type AppEndUser, type AppKey } from "@/api/api-apps"
import { ApiError } from "@/api/client"
import { listModels } from "@/api/model"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import type { Agent } from "@/types/agent"

import { CopyValue } from "./AppApiExample"

export type AppAction =
  | { kind: "create" }
  | { kind: "rename" | "toggle" | "register" | "issue"; app: ApiApp }
  | { kind: "user"; app: ApiApp; user: AppEndUser }
  | { kind: "rotate" | "revoke"; app: ApiApp; key: AppKey }

type Props = {
  action: AppAction
  agents: Agent[]
  onClose: () => void
  onChange: (id: string) => void
}

const titles = {
  create: "New app", rename: "Rename", toggle: "Change app status", issue: "Create app key",
  register: "Register end user", user: "Change user status", rotate: "Rotate", revoke: "Revoke",
}

export function AppActionDialog({ action, agents, onClose, onChange }: Props) {
  const { t } = useTranslation()
  const [value, setValue] = useState(action.kind === "rename" ? action.app.name : "")
  const [agent, setAgent] = useState("")
  const [models, setModels] = useState<string[] | null>(null)
  const [model, setModel] = useState("")
  const [days, setDays] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [secret, setSecret] = useState("")
  const [uncertain, setUncertain] = useState(false)

  useEffect(() => {
    if (action.kind !== "create") return
    let canceled = false
    listModels("chat").then(catalog => {
      if (!canceled) setModels(Object.values(catalog).flatMap(provider => provider.models
        .filter(item => item.category === "chat")
        .map(item => provider.provider_id + ":" + item.model_id)))
    }).catch(cause => {
      if (!canceled) {
        setModels([])
        setError(cause instanceof Error ? cause.message : t("Request failed"))
      }
    })
    return () => { canceled = true }
  }, [action.kind, t])

  function describe() {
    switch (action.kind) {
      case "create": return t("The app can only start sessions with this public agent and chat model. These bindings are fixed.")
      case "rename": return action.app.name
      case "toggle": return t(action.app.enabled ? "Block all new calls to {{name}}?" : "Allow calls to {{name}} with valid keys again?", { name: action.app.name })
      case "user": return t(action.user.enabled ? "Block {{name}} and keep their sessions?" : "Restore access to existing sessions for {{name}}?", { name: action.user.external_id })
      case "issue": return t("Each key can act for any enabled end user of {{name}}. Keep it on your server.", { name: action.app.name })
      case "register": return t("Use a stable ID from your service. Start with a letter or digit and use only ASCII letters, digits or . _ @ : -")
      case "rotate": return t("Replace {{name}} immediately and keep its expiry? The old key will stop working.", { name: action.key.name + " …" + action.key.suffix })
      case "revoke": return t("Permanently revoke {{name}}? New calls with this key will fail.", { name: action.key.name + " …" + action.key.suffix })
    }
  }

  const needsName = ["create", "rename", "register", "issue"].includes(action.kind)
  const blocked = busy || uncertain || (needsName && !value.trim())
    || (action.kind === "create" && (!agent || !model))
    || (action.kind === "register" && !/^[a-zA-Z0-9][a-zA-Z0-9_.@:-]{0,127}$/.test(value))
  const confirm = action.kind === "toggle" ? (action.app.enabled ? "Disable" : "Enable")
    : action.kind === "user" ? (action.user.enabled ? "Disable" : "Enable")
    : action.kind === "rename" ? "Save" : action.kind === "create" ? "Create" : titles[action.kind]

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (blocked) return
    setBusy(true)
    setError("")
    const name = value.trim()
    try {
      if (action.kind === "create") {
        const created = await apiApps.create({ name, agent_id: agent, model_spec: model })
        onChange(created.id)
        onClose()
        return
      }
      const id = action.app.id
      switch (action.kind) {
        case "rename": await apiApps.update(id, { name }); break
        case "toggle": await apiApps.update(id, { enabled: !action.app.enabled }); break
        case "register": await apiApps.register(id, value); break
        case "user": await apiApps.setUser(id, action.user.id, !action.user.enabled); break
        case "revoke": await apiApps.revoke(id, action.key.id); break
        case "issue": setSecret((await apiApps.issue(id, { name, days: days ? Number(days) : null })).secret); break
        case "rotate": setSecret((await apiApps.rotate(id, action.key.id)).secret); break
      }
      onChange(id)
      if (!["issue", "rotate"].includes(action.kind)) onClose()
    } catch (cause) {
      if (!(cause instanceof ApiError) || cause.status >= 500) {
        setUncertain(true)
        setError(t("Could not confirm the change. Close to refresh. Rotate any key whose secret was lost."))
      } else {
        setError(cause.message)
      }
    } finally {
      setBusy(false)
    }
  }

  function close() {
    if (busy) return
    if (uncertain) onChange(action.kind === "create" ? "" : action.app.id)
    onClose()
  }

  return (
    <Dialog open onOpenChange={next => { if (!next && !secret) close() }}>
      <DialogContent showCloseButton={!busy && !secret} className="max-h-[90dvh] w-[calc(100vw-24px)] overflow-auto">
        <DialogHeader>
          <DialogTitle>{t(secret ? "Save your app key" : titles[action.kind])}</DialogTitle>
          <DialogDescription className="break-words">
            {secret ? t("This secret is shown only once. Store it securely before closing.") : describe()}
          </DialogDescription>
        </DialogHeader>
        {secret ? (
          <>
            <code className="rounded-lg bg-muted p-3 break-all select-all">{secret}</code>
            <DialogFooter><CopyValue value={secret} /><Button type="button" onClick={close}>{t("Close")}</Button></DialogFooter>
          </>
        ) : (
          <form onSubmit={submit} className="space-y-4" aria-busy={busy}>
            {needsName && (
              <Field>
                <FieldLabel htmlFor="app-value">{t(action.kind === "register" ? "End user ID" : action.kind === "issue" ? "Key name" : "App name")}</FieldLabel>
                <Input id="app-value" required disabled={busy || uncertain} maxLength={action.kind === "register" ? 128 : 80}
                  autoComplete="off" value={value} onChange={event => setValue(event.target.value)} />
              </Field>
            )}
            {action.kind === "create" && (
              <>
                <Field>
                  <FieldLabel htmlFor="app-agent">{t("Public agent")}</FieldLabel>
                  <Select value={agent} disabled={busy || uncertain} onValueChange={id => setAgent(id ?? "")}>
                    <SelectTrigger id="app-agent" className="w-full">
                      <SelectValue>{agents.find(item => item.id === agent)?.name ?? t("Select an agent")}</SelectValue>
                    </SelectTrigger>
                    <SelectContent>
                      {agents.map(item => <SelectItem key={item.id} value={item.id}>{item.name} · {item.id}</SelectItem>)}
                    </SelectContent>
                  </Select>
                </Field>
                <Field>
                  <FieldLabel htmlFor="app-model">{t("Chat model")}</FieldLabel>
                  <Select value={model} disabled={busy || uncertain || !models?.length} onValueChange={id => setModel(id ?? "")}>
                    <SelectTrigger id="app-model" className="w-full">
                      <SelectValue>{model || t(!models ? "Loading models" : !models.length ? "No models available" : "Select a chat model")}</SelectValue>
                    </SelectTrigger>
                    <SelectContent>
                      {models?.map(id => <SelectItem key={id} value={id}>{id}</SelectItem>)}
                    </SelectContent>
                  </Select>
                </Field>
              </>
            )}
            {action.kind === "issue" && (
              <Field>
                <FieldLabel htmlFor="app-days">{t("Lifetime in days (1–365, optional)")}</FieldLabel>
                <Input id="app-days" type="number" min={1} max={365} step={1} placeholder={t("No expiry")}
                  disabled={busy || uncertain} value={days} onChange={e => setDays(e.target.value)} />
              </Field>
            )}
            {error && <p role="alert" className="text-destructive">{error}</p>}
            <DialogFooter>
              <Button type="button" variant="outline" disabled={busy} onClick={close}>{t(uncertain ? "Close" : "Cancel")}</Button>
              <Button type="submit" disabled={blocked} variant={["revoke", "rotate"].includes(action.kind) ? "destructive" : "default"}>
                {busy && <Spinner />}{t(confirm)}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}
