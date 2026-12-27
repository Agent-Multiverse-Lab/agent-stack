import { useState, type FormEvent } from "react"

import { mcpError, type McpAuth, type McpEndpoints, type McpTransport, type PersonalMcp, type PersonalMcpApi } from "@/api/personal-mcp"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { McpEnvEditor, type McpVariable } from "./McpEnvEditor"

interface Props {
  server?: PersonalMcp
  endpoints: McpEndpoints
  api: PersonalMcpApi
  onClose: () => void
  onSaved: (row: PersonalMcp) => void
}

const authLabels = { none: "None", bearer: "Bearer token", api_key: "API Key", oauth: "OAuth" }

export function McpFormModal({ server, endpoints, api, onClose, onSaved }: Props) {
  const { t } = useTranslation()
  const [name, setName] = useState(server?.name ?? "")
  const [slug, setSlug] = useState(server?.slug ?? "")
  const [description, setDescription] = useState(server?.description ?? "")
  const [url, setUrl] = useState(server?.url ?? Object.keys(endpoints)[0] ?? "")
  const [transport, setTransport] = useState<McpTransport>(server?.transport ?? "streamable_http")
  const [auth, setAuth] = useState<McpAuth>(server?.auth_mode ?? "none")
  const [header, setHeader] = useState(server?.api_key_header ?? "X-API-Key")
  const [credential, setCredential] = useState("")
  const [rows, setRows] = useState<McpVariable[]>(() =>
    Object.entries(server?.variables ?? {}).map(([key, header], id) => ({ key, header, value: "", id })))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const features = endpoints[url] ?? []
  const apiKeyHeader = auth === "api_key" ? header : null
  const sameTarget = server && server.url === url && server.transport === transport &&
    server.auth_mode === auth && server.api_key_header === apiKeyHeader
  const staticAuth = auth === "bearer" || auth === "api_key"
  const oauthAllowed = features.includes("oauth") && transport === "streamable_http"

  function clearDraftSecrets() {
    setCredential("")
    setRows((current) => current.map((row) => ({ ...row, value: "" })))
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy) return
    const headers = rows.map((row) => row.header.toLowerCase())
    if (apiKeyHeader) headers.push(apiKeyHeader.toLowerCase())
    if (new Set(rows.map((row) => row.key)).size !== rows.length || new Set(headers).size !== headers.length) {
      setError("Use unique variable names and request headers.")
      return
    }
    setBusy(true)
    setError("")
    try {
      const result = await api.save({
        name: name.trim(), slug, description: description.trim(), url, transport, auth_mode: auth,
        api_key_header: apiKeyHeader, revision: server?.revision,
        variables: Object.fromEntries(rows.map((row) => [row.key, row.header])),
        values: Object.fromEntries(rows.filter((row) => row.value).map((row) => [row.key, row.value])),
        ...(staticAuth && credential ? { credential } : {}),
      })
      onSaved(result)
    } catch (cause) {
      setError(mcpError(cause))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose() }}>
      <DialogContent showCloseButton={!busy} className="max-h-[90dvh] w-[calc(100vw-2rem)] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t(server ? "Edit personal MCP" : "Add personal MCP")}</DialogTitle>
          <DialogDescription>{t("Test and enable the service after saving. Only you can use this connection.")}</DialogDescription>
        </DialogHeader>
        <form className="grid gap-5" autoComplete="off" onSubmit={submit}>
          <fieldset disabled={busy} className="grid min-w-0 gap-4">
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="grid gap-2">
                <Label htmlFor="mcp-name">{t("Service name")}</Label>
                <Input id="mcp-name" required maxLength={96} value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <div className="grid gap-2">
                <Label htmlFor="mcp-slug">{t("Service ID")}</Label>
                <Input id="mcp-slug" required disabled={!!server} maxLength={20} placeholder="my-docs"
                  title={t("Use a lowercase letter first, then lowercase letters, numbers or hyphens. Up to 20 characters.")}
                  pattern="[a-z][a-z0-9\-]{0,19}" value={slug} onChange={(e) => setSlug(e.target.value)} />
              </div>
            </div>
            <div className="grid gap-2">
              <Label htmlFor="mcp-description">{t("Description")}</Label>
              <Input id="mcp-description" maxLength={400} value={description} onChange={(e) => setDescription(e.target.value)} />
            </div>
            <div className="grid min-w-0 gap-2">
              <Label htmlFor="mcp-address">{t("Server address")}</Label>
              <Select value={url} onValueChange={(next) => {
                if (next && next !== url) {
                  clearDraftSecrets()
                  setUrl(next)
                  setTransport("streamable_http")
                  if (auth === "oauth" && !endpoints[next]?.includes("oauth")) setAuth("none")
                }
              }}>
                <SelectTrigger id="mcp-address" className="w-full min-w-0"><SelectValue className="truncate">{url}</SelectValue></SelectTrigger>
                <SelectContent>{Object.keys(endpoints).map((entry) => <SelectItem value={entry} key={entry}>{entry}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="grid gap-2">
                <Label htmlFor="mcp-transport">{t("Transport")}</Label>
                <Select value={transport} onValueChange={(next) => {
                  if (next && next !== transport) {
                    clearDraftSecrets()
                    setTransport(next)
                    if (next === "sse" && auth === "oauth") setAuth("none")
                  }
                }}>
                  <SelectTrigger className="w-full" id="mcp-transport"><SelectValue>{transport === "sse" ? "SSE" : "Streamable HTTP"}</SelectValue></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="streamable_http">Streamable HTTP</SelectItem>
                    {features.includes("sse") && <SelectItem value="sse">SSE</SelectItem>}
                  </SelectContent>
                </Select>
              </div>
              <div className="grid gap-2">
                <Label htmlFor="mcp-auth">{t("Authentication")}</Label>
                <Select value={auth} onValueChange={(next) => {
                  if (next && next !== auth) { setAuth(next); setCredential("") }
                }}>
                  <SelectTrigger className="w-full" id="mcp-auth"><SelectValue>{t(authLabels[auth])}</SelectValue></SelectTrigger>
                  <SelectContent>
                    {Object.entries(authLabels).map(([key, label]) => (key !== "oauth" || oauthAllowed) &&
                      <SelectItem key={key} value={key}>{t(label)}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
            </div>
            {server && !sameTarget && <p className="text-xs text-destructive">{t("Changing the target or authentication clears saved credentials. Re-enter all variables.")}</p>}
            {auth === "api_key" && (
              <div className="grid gap-2">
                <Label htmlFor="mcp-key-header">{t("API key header")}</Label>
                <Input id="mcp-key-header" required maxLength={63} value={header} onChange={(e) => { setHeader(e.target.value); setCredential("") }} />
              </div>
            )}
            {staticAuth && (
              <div className="grid gap-2">
                <Label htmlFor="mcp-credential">{t(authLabels[auth])}</Label>
                <Input id="mcp-credential" type="password" autoComplete="new-password" maxLength={8192} value={credential}
                  placeholder={sameTarget && server.credential_set ? t("Saved · leave blank to keep") : ""}
                  onChange={(e) => setCredential(e.target.value)} />
                {auth === "bearer" && <p className="text-xs text-muted-foreground">{t("Enter the token without the Bearer prefix.")}</p>}
              </div>
            )}
            {auth === "oauth" && <p className="text-xs text-muted-foreground">{t("Save first, then authorize with the provider.")}</p>}
            <McpEnvEditor rows={rows} saved={sameTarget ? server.variables : {}} onChange={setRows} />
          </fieldset>
          {error && <p role="alert" className="text-destructive">{t(error)}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>{t("Cancel")}</Button>
            <Button type="submit" disabled={busy || !name.trim() || !slug || !features.includes(transport) || (auth === "oauth" && !oauthAllowed)}>
              {busy && <Spinner />}{t(server ? "Save changes" : "Save")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
