import { useState } from "react"
import { Pencil } from "lucide-react"
import { toast } from "sonner"

import { getAgentContext, saveAgentPrompt } from "@/api/agent"
import { ApiError } from "@/api/client"
import { Button } from "@/components/ui/button"
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"

type Props = {
  agentId: string
  value: string
  onChange: (prompt: string) => void
}

export function AgentPromptEditor({ agentId, value, onChange }: Props) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState(value)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [conflict, setConflict] = useState(false)
  const [compared, setCompared] = useState(false)

  function toggle(next: boolean) {
    if (busy || (!next && draft !== value)) return
    if (next) {
      setDraft(value)
      setError("")
      setConflict(false)
      setCompared(false)
    }
    setOpen(next)
  }

  async function saveOrCompare() {
    if (busy) return
    setBusy(true)
    setError("")
    try {
      if (conflict) {
        const latest = await getAgentContext(agentId)
        onChange(latest.system_prompt)
        setCompared(true)
        setConflict(false)
        return
      }
      await saveAgentPrompt(agentId, value, draft)
      onChange(draft)
      setOpen(false)
      toast.success(t("System prompt saved"))
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        setConflict(true)
        setCompared(false)
        setError(t("The prompt changed. Compare the latest version before saving."))
      } else {
        setError(cause instanceof Error ? cause.message : t("Request failed"))
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={toggle}>
      <DialogTrigger render={<Button type="button" variant="outline" size="sm" />}>
        <Pencil />{t("Edit system prompt")}
      </DialogTrigger>
      <DialogContent showCloseButton={false} className="max-h-[90dvh] w-[min(92vw,52rem)] max-w-none overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t("Edit system prompt")}</DialogTitle>
          <DialogDescription>{t("This affects new sessions for all users of this agent. Existing sessions keep their configuration.")}</DialogDescription>
        </DialogHeader>
        {compared && (
          <div className="grid gap-2">
            <span className="text-xs text-muted-foreground">{t("Latest saved prompt")}</span>
            <pre className="max-h-36 overflow-y-auto rounded-lg bg-muted p-3 text-xs break-all whitespace-pre-wrap">{value || t("Not configured")}</pre>
          </div>
        )}
        <Textarea
          aria-label={t("Prompt draft")}
          className="h-[min(40dvh,25rem)] field-sizing-fixed resize-y font-mono text-sm leading-relaxed"
          value={draft}
          disabled={busy}
          maxLength={65536}
          onChange={(event) => setDraft(event.target.value)}
        />
        {error && <p role="alert" className="text-destructive">{error}</p>}
        <DialogFooter>
          <Button type="button" variant="outline" disabled={busy} onClick={() => setOpen(false)}>{t("Cancel")}</Button>
          <Button type="button" disabled={busy || (!conflict && draft === value)} onClick={() => void saveOrCompare()}>
            {t(conflict ? "Compare latest" : "Save prompt")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
