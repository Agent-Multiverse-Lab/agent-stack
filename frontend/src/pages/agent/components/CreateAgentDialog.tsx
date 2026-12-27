import { useId, useRef, useState, type FormEvent } from "react"
import { Plus } from "lucide-react"
import { toast } from "sonner"

import { createSharedAgent, type AgentBackend } from "@/api/agent-lifecycle"
import { ApiError } from "@/api/client"
import { AgentAvatar } from "@/components/common/AgentAvatar"
import { Button } from "@/components/ui/button"
import {
  Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog"
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import type { Agent } from "@/types/agent"

type Props = {
  agents: Agent[]
  onRefresh: () => void
}

export function CreateAgentDialog({ agents, onRefresh }: Props) {
  const { t } = useTranslation()
  const id = useId()
  const nameInput = useRef<HTMLInputElement>(null)
  const [open, setOpen] = useState(false)
  const [sourceId, setSourceId] = useState("")
  const [name, setName] = useState("")
  const [slug, setSlug] = useState("")
  const [description, setDescription] = useState("")
  const [backend, setBackend] = useState<AgentBackend>("LeaderAgent")
  const [internal, setInternal] = useState(true)
  const [enabled, setEnabled] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState("")
  const [uncertain, setUncertain] = useState(false)

  const source = agents.find(agent => agent.id === sourceId)
  const isInternal = source?.internal_only ?? internal
  const locked = saving || uncertain
  const validSlug = /^[a-z][a-z0-9_-]{0,63}$/.test(slug)
  const conflict = slug === "settings" || agents.some(agent => agent.id === slug)
  const canSubmit = !locked && !!name.trim() && validSlug && !conflict && description.length <= 2000 && (!sourceId || !!source)

  function selectSource(value: string | null) {
    const agent = agents.find(item => item.id === value)
    setSourceId(agent?.id ?? "")
    setName(agent ? Array.from(t("Copy of {{name}}", { name: agent.name })).slice(0, 128).join("") : "")
    setSlug(agent ? agent.id.toLowerCase().slice(0, 59) + "-copy" : "")
    setDescription(agent?.description ?? "")
    setEnabled(false)
    setError("")
  }

  function handleOpen(next: boolean) {
    if (saving) return
    if (next) {
      selectSource(null)
      setInternal(true)
      setBackend("LeaderAgent")
      setUncertain(false)
    } else if (uncertain) {
      onRefresh()
    }
    setOpen(next)
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSubmit) return
    setSaving(true)
    setError("")
    const fields = { slug, name: name.trim(), description: description.trim(), enabled }
    try {
      await createSharedAgent(source
        ? { ...fields, source_id: source.id }
        : { ...fields, backend_id: backend, internal_only: internal })
      setOpen(false)
      onRefresh()
      toast.success(t("Agent created"))
    } catch (caught) {
      if (!(caught instanceof ApiError) || caught.status >= 500) {
        setUncertain(true)
        setError(t("Creation could not be confirmed. Close to refresh the list before trying again."))
      } else if (source && caught.status === 422) {
        setError(t("Check the source agent’s configuration and MCP servers before copying."))
      } else {
        setError(caught.status === 409 ? t("This agent ID is taken or reserved.") : caught.message)
      }
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpen}>
      <DialogTrigger render={<Button type="button" />}>
        <Plus aria-hidden />{t("New agent")}
      </DialogTrigger>
      <DialogContent initialFocus={nameInput} showCloseButton={!locked}
        className="flex max-h-[calc(100dvh-24px)] w-[calc(100vw-24px)] max-w-lg flex-col gap-0 overflow-hidden p-0">
        <DialogHeader className="px-5 pt-5 pr-12 pb-3">
          <DialogTitle className="text-[16px]">{t("New agent")}</DialogTitle>
          <DialogDescription>{t("All users can see this agent and its configuration, even when disabled.")}</DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} aria-busy={saving} className="flex min-h-0 flex-col">
          <div className="min-h-0 space-y-4 overflow-y-auto overscroll-contain px-5 py-2">
            {agents.length > 0 && (
              <Field>
                <FieldLabel htmlFor={id + "-source"}>{t("Copy from")}</FieldLabel>
                <Select value={sourceId} onValueChange={selectSource} disabled={locked}>
                  <SelectTrigger id={id + "-source"} className="w-full">
                    <SelectValue className="truncate">{source ? source.name + " · " + source.id : t("Start from scratch")}</SelectValue>
                  </SelectTrigger>
                  <SelectContent alignItemWithTrigger={false} className="max-w-[calc(100vw-56px)]">
                    <SelectItem value="">{t("Start from scratch")}</SelectItem>
                    {agents.map(agent => (
                      <SelectItem value={agent.id} key={agent.id}>
                        <span className="block max-w-[min(400px,calc(100vw-116px))] truncate">{agent.name} · {agent.id}</span>
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                {source && <FieldDescription>{t("Keeps the agent type, visibility, prompts, summary settings and MCP selection. Excludes models, skills and chats.")}</FieldDescription>}
              </Field>
            )}
            <div className="flex items-center gap-3">
              <AgentAvatar seed={slug || "agent"} className="size-12" />
              <Field className="min-w-0">
                <FieldLabel htmlFor={id + "-name"}>{t("Agent name")}</FieldLabel>
                <Input id={id + "-name"} ref={nameInput} value={name} maxLength={128} required disabled={locked}
                  onChange={event => setName(event.target.value)} />
              </Field>
            </div>
            <Field>
              <FieldLabel htmlFor={id + "-slug"}>{t("Agent ID")}</FieldLabel>
              <Input id={id + "-slug"} value={slug} required maxLength={64} disabled={locked} autoCapitalize="none"
                autoComplete="off" spellCheck={false} placeholder="research-assistant"
                aria-invalid={!!slug && (!validSlug || conflict)} aria-describedby={id + "-hint"}
                onChange={event => { setSlug(event.target.value); setError("") }} />
              <FieldDescription id={id + "-hint"}>
                {t("Start with a lowercase letter. Use up to 64 lowercase letters, digits, hyphens or underscores. The ID is permanent.")}
              </FieldDescription>
              {conflict && <FieldError>{t("This agent ID is taken or reserved.")}</FieldError>}
            </Field>
            <Field>
              <FieldLabel htmlFor={id + "-description"}>{t("Description")}</FieldLabel>
              <Textarea id={id + "-description"} value={description} maxLength={2000} disabled={locked} rows={3}
                className="field-sizing-fixed resize-y" onChange={event => setDescription(event.target.value)} />
              {description.length > 2000 && <FieldError>{t("Shorten the description to 2,000 characters.")}</FieldError>}
            </Field>
            {!source && (
              <Field>
                <FieldLabel htmlFor={id + "-type"}>{t("Agent type")}</FieldLabel>
                <Select value={backend} disabled={locked} onValueChange={value => { if (value) setBackend(value) }}>
                  <SelectTrigger id={id + "-type"} className="w-full">
                    <SelectValue>{t(backend === "LeaderAgent" ? "General coordinator" : "Task specialist")}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="LeaderAgent">{t("General coordinator")}</SelectItem>
                    <SelectItem value="SubAgentGraph">{t("Task specialist")}</SelectItem>
                  </SelectContent>
                </Select>
                <FieldDescription>{t("New agents use all configured MCP servers by default.")}</FieldDescription>
              </Field>
            )}
            <Field>
              <div className="flex items-center justify-between gap-2">
                <FieldLabel htmlFor={id + "-public"}>{t("Public")}</FieldLabel>
                <Switch id={id + "-public"} checked={!isInternal} onCheckedChange={value => setInternal(!value)}
                  disabled={locked || !!source} aria-describedby={id + "-scope"} />
              </div>
              <FieldDescription id={id + "-scope"}>
                {t(isInternal ? "Internal agents can only be used in collaboration when enabled."
                  : "Once enabled, anyone can start a chat with this agent or use it in collaboration.")}
              </FieldDescription>
            </Field>
            <Field orientation="horizontal">
              <FieldLabel htmlFor={id + "-enabled"} className="flex-1">{t("Enable agent")}</FieldLabel>
              <Switch id={id + "-enabled"} checked={enabled} onCheckedChange={setEnabled} disabled={locked} />
            </Field>
          </div>
          <div className="shrink-0 px-5 pt-2 pb-5">
            {error && <FieldError>{error}</FieldError>}
            <DialogFooter>
              <DialogClose render={<Button variant="outline" disabled={saving} />}>{t(uncertain ? "Close" : "Cancel")}</DialogClose>
              <Button type="submit" disabled={!canSubmit}>
                {saving && <Spinner aria-hidden className="motion-reduce:animate-none" />}
                {t(saving ? "Saving..." : "Create")}
              </Button>
            </DialogFooter>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  )
}
