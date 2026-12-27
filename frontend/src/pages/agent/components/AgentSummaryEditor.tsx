import { useId, useState } from "react"
import { Pencil } from "lucide-react"
import { toast } from "sonner"

import { getAgentContext, saveAgentSummary } from "@/api/agent"
import { ApiError } from "@/api/client"
import { Button } from "@/components/ui/button"
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import type { AgentSummary } from "@/types/agent"

type Props = {
  agentId: string
  value: AgentSummary
  onChange: (summary: AgentSummary) => void
}

const limits = [
  { key: "summary_threshold", label: "Summary threshold (K tokens)", min: 1 },
  { key: "summary_keep_messages", label: "Recent messages retained", min: 1 },
  { key: "summary_tool_result_token_limit", label: "Tool result token limit", min: 0 },
] as const

function summaryValues(value: AgentSummary | ReturnType<typeof formatDraft>): AgentSummary {
  return {
    summary_threshold: Number(value.summary_threshold),
    summary_keep_messages: Number(value.summary_keep_messages),
    summary_tool_result_token_limit: Number(value.summary_tool_result_token_limit),
    summary_prompt: value.summary_prompt,
  }
}

function formatDraft(value: AgentSummary) {
  return {
    summary_threshold: String(value.summary_threshold),
    summary_keep_messages: String(value.summary_keep_messages),
    summary_tool_result_token_limit: String(value.summary_tool_result_token_limit),
    summary_prompt: value.summary_prompt,
  }
}

export function AgentSummaryEditor({ agentId, value, onChange }: Props) {
  const { t } = useTranslation()
  const id = useId()
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState(() => formatDraft(value))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [conflict, setConflict] = useState(false)
  const [compared, setCompared] = useState(false)
  const changed = draft.summary_prompt !== value.summary_prompt || limits.some(({ key }) => draft[key] !== String(value[key]))
  const validLimits = limits.every(({ key, min }) =>
    /^\d+$/.test(draft[key]) && Number(draft[key]) >= min && Number(draft[key]) <= 2147483647
  )
  const prompt = draft.summary_prompt
  const validPrompt = !prompt || (!prompt.includes("\0") && /^(?:[^{}]|\{\{|\}\})*\{messages\}(?:[^{}]|\{\{|\}\})*$/.test(prompt))

  function toggle(next: boolean) {
    if (busy || (!next && changed)) return
    if (next) {
      setDraft(formatDraft(value))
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
        onChange(summaryValues(await getAgentContext(agentId)))
        setCompared(true)
        setConflict(false)
        return
      }
      const summary = summaryValues(draft)
      await saveAgentSummary(agentId, summaryValues(value), summary)
      onChange(summary)
      setOpen(false)
      toast.success(t("Summary settings saved"))
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        setConflict(true)
        setCompared(false)
        setError(t("Summary settings changed. Compare the latest version before saving."))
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
        <Pencil />{t("Edit summary settings")}
      </DialogTrigger>
      <DialogContent showCloseButton={false} className="max-h-[90dvh] w-[min(92vw,48rem)] max-w-none overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t("Edit summary settings")}</DialogTitle>
          <DialogDescription>{t("This affects new sessions for all users of this agent. Existing sessions keep their configuration.")}</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3 sm:grid-cols-3">
          {limits.map(({ key, label, min }) => (
            <Field key={key}>
              <FieldLabel htmlFor={`${id}-${key}`}>{t(label)}</FieldLabel>
              <Input
                id={`${id}-${key}`}
                type="number"
                min={min}
                max={2147483647}
                step={1}
                required
                disabled={busy}
                value={draft[key]}
                onChange={(event) => setDraft({ ...draft, [key]: event.target.value })}
              />
              {compared && <p className="text-xs text-muted-foreground">{t("Latest value")} {value[key]}</p>}
            </Field>
          ))}
        </div>
        <p className="text-xs text-muted-foreground">{t("Set the tool result limit to 0 to omit previews.")}</p>
        <Field>
          <FieldLabel htmlFor={`${id}-prompt`}>{t("Summary prompt")}</FieldLabel>
          <Textarea
            id={`${id}-prompt`}
            aria-describedby={`${id}-help`}
            aria-invalid={!validPrompt}
            className="h-[min(24dvh,14rem)] field-sizing-fixed resize-y font-mono text-sm leading-relaxed"
            value={prompt}
            placeholder={t("Default summary prompt")}
            disabled={busy}
            maxLength={65536}
            onChange={(event) => setDraft({ ...draft, summary_prompt: event.target.value })}
          />
          <p id={`${id}-help`} className={validPrompt ? "text-xs text-muted-foreground" : "text-xs text-destructive"}>
            {t("Use {messages} exactly once. Double literal braces, or leave the prompt blank to use the default.")}
          </p>
        </Field>
        {compared && (
          <div className="grid gap-2">
            <span className="text-xs text-muted-foreground">{t("Latest saved prompt")}</span>
            <pre className="max-h-28 overflow-y-auto rounded-lg bg-muted p-3 text-xs break-all whitespace-pre-wrap">{value.summary_prompt || t("Default summary prompt")}</pre>
          </div>
        )}
        {!validLimits && <p role="alert" className="text-destructive">{t("Enter whole numbers up to 2,147,483,647. Only the tool result limit can be zero.")}</p>}
        {error && <p role="alert" className="text-destructive">{error}</p>}
        <DialogFooter>
          <Button type="button" variant="outline" disabled={busy} onClick={() => setOpen(false)}>{t("Cancel")}</Button>
          <Button type="button" disabled={busy || (!conflict && (!validLimits || !validPrompt || !changed))} onClick={() => void saveOrCompare()}>
            {t(conflict ? "Compare latest" : "Save summary settings")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
