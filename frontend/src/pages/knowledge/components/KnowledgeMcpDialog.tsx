import { useEffect, useId, useState } from "react"
import { Copy, KeyRound, Plug } from "lucide-react"
import { toast } from "sonner"

import { issueKnowledgeMcpKey, listKnowledgeMcpKeys, revokeKnowledgeMcpKey } from "@/api/knowledge-mcp"
import type { IssuedKnowledgeMcpKey, KnowledgeMcpKey } from "@/api/knowledge-mcp"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { formatDateTime } from "@/pages/knowledge/lib/format"

interface Library {
  kbId: string
  name: string
}

export function KnowledgeMcpButton({ kbId, name }: Library) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  return <>
    <Button variant="ghost" size="icon-sm" aria-label={t("MCP access")} title={t("MCP access")} aria-haspopup="dialog" onClick={() => setOpen(true)}>
      <Plug />
    </Button>
    {open && <KnowledgeMcpDialog key={kbId} kbId={kbId} name={name} onClose={() => setOpen(false)} />}
  </>
}

function CopyValue({ label, value }: { label: string; value: string }) {
  const { t } = useTranslation()
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      toast.success(t("MCP value copied"))
    } catch {
      toast.error(t("Unable to copy. Select the text and copy it manually."))
    }
  }
  return <div className="grid min-w-0 gap-1">
    <span className="text-xs font-medium">{label}</span>
    <div className="flex min-w-0 items-center gap-2 rounded-md bg-muted py-1 pr-1 pl-3">
      <code className="min-w-0 flex-1 text-xs break-all select-all">{value}</code>
      <Button variant="ghost" size="icon-sm" aria-label={t("Copy {{label}}", { label })} onClick={copy}><Copy /></Button>
    </div>
  </div>
}

function KnowledgeMcpDialog({ kbId, name, onClose }: Library & { onClose: () => void }) {
  const { t } = useTranslation()
  const id = useId()
  const [keys, setKeys] = useState<KnowledgeMcpKey[] | null>(null)
  const [reload, setReload] = useState(0)
  const [label, setLabel] = useState("")
  const [days, setDays] = useState("30")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  const [issued, setIssued] = useState<IssuedKnowledgeMcpKey | null>(null)
  const [confirm, setConfirm] = useState("")
  const valid = label.trim() && Number.isInteger(Number(days)) && Number(days) >= 1 && Number(days) <= 365

  useEffect(() => {
    let current = true
    listKnowledgeMcpKeys(kbId)
      .then(data => { if (current) setKeys(data) })
      .catch(() => { if (current) setError(true) })
    return () => { current = false }
  }, [kbId, reload])

  async function issue() {
    if (busy || !valid || !keys || issued) return
    setBusy(true)
    setError(false)
    setConfirm("")
    try {
      const result = await issueKnowledgeMcpKey(kbId, label.trim(), Number(days))
      const { id, name, prefix, created_at, expires_at } = result
      setKeys([{ id, name, prefix, created_at, expires_at }, ...keys])
      setIssued(result)
      setLabel("")
    } catch {
      setError(true)
    } finally {
      setBusy(false)
    }
  }

  async function revoke(keyId: string) {
    if (!keys || busy || confirm !== keyId) return
    setBusy(true)
    setError(false)
    try {
      await revokeKnowledgeMcpKey(kbId, keyId)
      setKeys(keys.filter(key => key.id !== keyId))
      if (issued?.id === keyId) setIssued(null)
      setConfirm("")
      toast.success(t("MCP key revoked"))
    } catch {
      setError(true)
    } finally {
      setBusy(false)
    }
  }

  return <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
    <DialogContent className="max-h-[90dvh] w-[calc(100%-2rem)] max-w-xl overflow-y-auto" showCloseButton={!busy}>
      <DialogHeader>
        <DialogTitle className="truncate pr-6">{t("MCP access")} · {name}</DialogTitle>
        <DialogDescription>{t("MCP keys grant read-only access to this collection. Remote hosts must be allowed by an administrator.")}</DialogDescription>
      </DialogHeader>
      <section className="grid min-w-0 gap-3">
        <CopyValue label={t("Streamable HTTP endpoint")} value={window.location.origin + "/api/mcp"} />
        <CopyValue label={t("Request header")} value="Authorization: Bearer <API Key>" />
        <CopyValue label={t("Knowledge base ID")} value={kbId} />
        <p className="text-xs text-muted-foreground">{t("Check access with list_kbs, then pass this kb_id to query_kb.")}</p>
      </section>
      <section className="grid min-w-0 gap-3 border-t pt-4" aria-busy={busy}>
        <h3 className="flex items-center gap-2 font-medium"><KeyRound className="size-4" />{t("MCP keys")}</h3>
        {error && <div role="alert" className="flex items-center justify-between gap-2 text-sm text-destructive">
          {t("Unable to manage MCP keys. Check your permissions and try again.")}
          {!keys && <Button variant="outline" size="sm" onClick={() => { setError(false); setReload(reload + 1) }}>{t("Retry")}</Button>}
        </div>}
        {!keys && !error && <Spinner />}
        {keys && (issued ? <div className="grid min-w-0 gap-2 rounded-lg border p-3">
          <p role="status" className="text-sm font-medium">{t("Save this key now. It will only be shown once.")}</p>
          <CopyValue label={t("New MCP key")} value={issued.token} />
          <Button variant="outline" size="sm" className="justify-self-end" onClick={() => setIssued(null)}>{t("I saved the key")}</Button>
        </div> : <form className="flex flex-wrap items-end gap-2" onSubmit={event => { event.preventDefault(); void issue() }}>
          <div className="grid min-w-32 flex-1 gap-2">
            <Label htmlFor={id + "-name"}>{t("MCP key name")}</Label>
            <Input id={id + "-name"} maxLength={80} required disabled={busy} autoComplete="off" value={label} onChange={event => setLabel(event.target.value)} />
          </div>
          <div className="grid w-28 gap-2">
            <Label htmlFor={id + "-days"}>{t("Validity (days)")}</Label>
            <Input id={id + "-days"} type="number" min={1} max={365} required disabled={busy} value={days} onChange={event => setDays(event.target.value)} />
          </div>
          <Button type="submit" disabled={busy || !valid}>{busy && !confirm && <Spinner />}{t("Create MCP key")}</Button>
        </form>)}
        {keys?.length === 0 && <p className="text-xs text-muted-foreground">{t("No unexpired MCP keys")}</p>}
        {keys && keys.length > 0 && <ul className="divide-y">
          {keys.map(key => <li key={key.id} className="flex flex-wrap items-center gap-2 py-2">
            <div className="grid min-w-0 flex-1 gap-1">
              <p className="truncate text-sm font-medium" title={key.name}>{key.name}</p>
              <p className="text-xs text-muted-foreground">{key.prefix}… · {t("Expires {{date}}", { date: formatDateTime(key.expires_at) })}</p>
            </div>
            {confirm === key.id ? <>
              <Button variant="ghost" size="sm" disabled={busy} onClick={() => setConfirm("")}>{t("Cancel")}</Button>
              <Button variant="destructive" size="sm" disabled={busy} onClick={() => revoke(key.id)}>{busy && <Spinner />}{t("Confirm revocation")}</Button>
            </> : <Button variant="ghost" size="sm" disabled={busy} onClick={() => setConfirm(key.id)}>{t("Revoke MCP key")}</Button>}
          </li>)}
        </ul>}
      </section>
    </DialogContent>
  </Dialog>
}
