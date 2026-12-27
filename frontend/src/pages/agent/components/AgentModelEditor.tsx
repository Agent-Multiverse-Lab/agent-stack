import { useEffect, useState } from "react"
import { Check, Pencil } from "lucide-react"
import { toast } from "sonner"

import { getAgentContext, saveAgentModel } from "@/api/agent"
import { ApiError } from "@/api/client"
import { listModels } from "@/api/model"
import { Button } from "@/components/ui/button"
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { useTranslation } from "@/i18n"

type Props = {
  agentId: string
  value: string
  onChange: (provider: string, model: string) => void
}

export function AgentModelEditor({ agentId, value, onChange }: Props) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState(value)
  const [search, setSearch] = useState("")
  const [models, setModels] = useState<string[] | null>(null)
  const [catalogError, setCatalogError] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [conflict, setConflict] = useState(false)

  useEffect(() => {
    if (!open) return
    let canceled = false
    listModels("chat").then((catalog) => {
      if (canceled) return
      setModels(Object.values(catalog).flatMap(({ provider_id, models }) =>
        models.filter((model) => model.category === "chat").map((model) => `${provider_id}:${model.model_id}`)
      ))
    }).catch((cause) => {
      if (!canceled) setCatalogError(cause instanceof Error ? cause.message : t("Request failed"))
    })
    return () => { canceled = true }
  }, [open, t])

  function toggle(next: boolean) {
    if (busy || (!next && draft !== value)) return
    if (next) {
      setDraft(value)
      setSearch("")
      setModels(null)
      setCatalogError("")
      setError("")
      setConflict(false)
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
        onChange(latest.provider_id, latest.model)
        setConflict(false)
        return
      }
      await saveAgentModel(agentId, value || null, draft || null)
      const [provider, ...model] = draft.split(":")
      onChange(provider, model.join(":"))
      setOpen(false)
      toast.success(t("Collaboration model saved"))
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        setConflict(true)
        setError(t("The model changed. Compare the latest selection before saving."))
      } else {
        setError(cause instanceof Error ? cause.message : t("Request failed"))
      }
    } finally {
      setBusy(false)
    }
  }

  const choices = models?.filter((model) => model.toLowerCase().includes(search.trim().toLowerCase()))
  const inherit = t("Inherit caller’s model")
  return (
    <Dialog open={open} onOpenChange={toggle}>
      <DialogTrigger render={<Button type="button" variant="outline" size="sm" />}>
        <Pencil />{t("Edit collaboration model")}
      </DialogTrigger>
      <DialogContent showCloseButton={false} className="max-h-[90dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t("Edit collaboration model")}</DialogTitle>
          <DialogDescription>
            {t("Choose a chat model for all users of this agent in collaborations. Saved session models and regular chats stay unchanged.")}
          </DialogDescription>
        </DialogHeader>
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 rounded-lg bg-muted p-3 text-xs">
          <dt className="text-muted-foreground">{t("Saved model")}</dt>
          <dd className="font-mono break-all">{value || inherit}</dd>
          <dt className="text-muted-foreground">{t("Selected model")}</dt>
          <dd className="font-mono break-all">{draft || inherit}</dd>
        </dl>
        <Input
          aria-label={t("Search models")}
          placeholder={t("Search models")}
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          disabled={busy}
        />
        <div className="max-h-[35dvh] space-y-1 overflow-y-auto">
          {["", ...(choices ?? [])].map((spec) => (
            <Button
              key={spec}
              type="button"
              variant={draft === spec ? "secondary" : "ghost"}
              className="h-auto min-h-9 w-full justify-between gap-2 text-left break-all whitespace-normal"
              aria-pressed={draft === spec}
              disabled={busy}
              onClick={() => setDraft(spec)}
            >
              {spec || inherit}
              {draft === spec && <Check aria-hidden />}
            </Button>
          ))}
          {catalogError ? <p role="alert" className="text-destructive">{catalogError}</p> : !choices ? (
            <p role="status" className="p-2 text-muted-foreground">{t("Loading models")}</p>
          ) : choices.length === 0 && (
            <p role="status" className="p-2 text-muted-foreground">{t("No models available")}</p>
          )}
        </div>
        {error && <p role="alert" className="text-destructive">{error}</p>}
        <DialogFooter>
          <Button type="button" variant="outline" disabled={busy} onClick={() => setOpen(false)}>{t("Cancel")}</Button>
          <Button type="button" disabled={busy || (!conflict && draft === value)} onClick={() => void saveOrCompare()}>
            {t(conflict ? "Compare latest" : "Save model")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
