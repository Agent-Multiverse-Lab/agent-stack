import { useId, useRef, useState } from "react"
import type { FormEvent } from "react"
import { Save, X } from "lucide-react"
import { toast } from "sonner"

import { updateAgent } from "@/api/agent"
import { AgentAvatar } from "@/components/common/AgentAvatar"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import { cn } from "@/lib/utils"
import type { Agent } from "@/types/agent"
import { AgentConfiguration } from "@/pages/agent/components/AgentConfiguration"

function AgentStatusMeta({
  enabled,
  statusLabel,
  scopeLabel,
}: {
  enabled: boolean
  statusLabel: string
  scopeLabel: string
}) {
  return (
    <div className="flex shrink-0 items-center gap-2">
      <Badge variant="secondary" className="rounded-md px-1.5 py-0 text-[11px] font-normal">
        {scopeLabel}
      </Badge>
      <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
        <span
          aria-hidden
          className={cn(
            "size-1.5 rounded-full",
            enabled ? "bg-success" : "bg-muted-foreground/35"
          )}
        />
        <span>{statusLabel}</span>
      </span>
    </div>
  )
}

export function AgentCard({
  agent,
  onUpdated,
}: {
  agent: Agent
  onUpdated: (updated: Agent) => void
}) {
  const { t } = useTranslation()
  const formId = useId()
  const nameInput = useRef<HTMLInputElement>(null)
  const [open, setOpen] = useState(false)
  const [name, setName] = useState(agent.name)
  const [description, setDescription] = useState(agent.description)
  const [enabled, setEnabled] = useState(agent.enabled)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState("")
  const trimmedName = name.trim()
  const nameError = trimmedName.length === 0 ? t("Agent name cannot be empty") : ""
  const hasChanges = trimmedName !== agent.name || description !== agent.description || enabled !== agent.enabled
  const canSave = hasChanges && !nameError && trimmedName.length <= 128 && !saving
  const scopeLabel = t(agent.internal_only ? "Internal" : "Public")

  function handleOpenChange(nextOpen: boolean) {
    if (saving) return
    if (nextOpen) {
      setName(agent.name)
      setDescription(agent.description)
      setEnabled(agent.enabled)
      setError("")
    }
    setOpen(nextOpen)
  }

  async function handleSave(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSave) return
    setSaving(true)
    setError("")
    try {
      const updated = await updateAgent(agent.id, { name: name.trim(), description, enabled })
      onUpdated(updated)
      setOpen(false)
      toast.success(t("Agent updated"))
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("Request failed"))
    } finally {
      setSaving(false)
    }
  }

  return (
    <article aria-label={agent.name} className="h-full">
      <Sheet open={open} onOpenChange={handleOpenChange}>
        <Card className="relative h-full cursor-pointer gap-3 rounded-xl border border-border bg-card p-4 transition-colors hover:border-input hover:bg-muted/35">
          <div className={cn("flex flex-1 flex-col gap-3", !agent.enabled && "opacity-75")}>
            <div className="flex min-w-0 items-center justify-between gap-3">
              <div className="flex min-w-0 items-center gap-3">
                <AgentAvatar seed={agent.id} className="size-9 rounded-lg" />
                <div className="min-w-0 space-y-0.5">
                  <h3 className="truncate text-sm font-semibold tracking-tight">{agent.name}</h3>
                  <p className="truncate font-mono text-xs text-muted-foreground">{agent.id}</p>
                </div>
              </div>
              <AgentStatusMeta
                enabled={agent.enabled}
                statusLabel={t(agent.enabled ? "Enabled" : "Disabled")}
                scopeLabel={scopeLabel}
              />
            </div>
            <p className="line-clamp-2 min-h-[2.6rem] break-words text-[13px] leading-relaxed text-muted-foreground">
              {agent.description || t("No description")}
            </p>
          </div>
          <SheetTrigger
            render={
              <Button
                variant="ghost"
                aria-label={t("View {{name}} details", { name: agent.name })}
                className="absolute inset-0 z-10 h-full w-full rounded-xl border-0 p-0 hover:bg-transparent focus-visible:ring-inset"
              />
            }
          />
        </Card>

        <SheetContent side="right" showCloseButton={false} initialFocus={nameInput}
          className="gap-0 rounded-none data-[side=right]:w-[30rem] data-[side=right]:max-w-[30rem]">
          <SheetHeader className="shrink-0 flex-row items-center justify-between gap-3 border-b border-border px-6 py-4">
            <div className="flex min-w-0 items-center gap-3">
              <AgentAvatar seed={agent.id} className="size-9 rounded-lg" />
              <SheetTitle className="min-w-0 truncate text-base font-semibold tracking-tight">
                {agent.name}
              </SheetTitle>
            </div>
            <SheetDescription className="sr-only">{t("Agent details")}</SheetDescription>
            <SheetClose render={<Button variant="ghost" size="icon-sm" disabled={saving} aria-label={t("Close")} />}>
              <X aria-hidden />
            </SheetClose>
          </SheetHeader>
          <form id={formId} className="min-h-0 flex-1 space-y-5 overflow-y-auto px-6 py-5" onSubmit={handleSave} aria-busy={saving}>
            <Field
              orientation="horizontal"
              className="rounded-lg bg-muted/40 px-3.5 py-2.5"
            >
              <FieldLabel htmlFor={`${formId}-enabled`} className="flex-1">{t("Enable agent")}</FieldLabel>
              <Switch id={`${formId}-enabled`} checked={enabled} onCheckedChange={setEnabled} disabled={saving} />
            </Field>
            <Field data-invalid={Boolean(nameError) || undefined}>
              <FieldLabel htmlFor={`${formId}-name`}>{t("Agent name")}</FieldLabel>
              <Input
                id={`${formId}-name`}
                ref={nameInput}
                value={name}
                onChange={(event) => setName(event.target.value)}
                maxLength={128}
                required
                aria-invalid={Boolean(nameError) || undefined}
                disabled={saving}
              />
              {nameError && <FieldError>{nameError}</FieldError>}
            </Field>
            <Field>
              <FieldLabel htmlFor={`${formId}-description`}>{t("Description")}</FieldLabel>
              <Textarea id={`${formId}-description`} value={description} onChange={(event) => setDescription(event.target.value)}
                rows={3} className="h-24 min-h-0 resize-none overflow-y-auto field-sizing-fixed" disabled={saving} />
            </Field>
            <div className="space-y-4 border-t border-border pt-5">
              <p className="text-xs font-medium text-muted-foreground">{t("Runtime configuration")}</p>
              <dl className="grid grid-cols-2 gap-3 rounded-lg bg-muted/30 px-3.5 py-2.5 text-sm">
                <div className="min-w-0 space-y-0.5">
                  <dt className="text-[11px] text-muted-foreground">{t("Agent ID")}</dt>
                  <dd className="break-words font-mono text-xs">{agent.id}</dd>
                </div>
                <div className="min-w-0 space-y-0.5">
                  <dt className="text-[11px] text-muted-foreground">{t("Visibility")}</dt>
                  <dd className="text-xs font-medium">{scopeLabel}</dd>
                </div>
              </dl>
              {open && <AgentConfiguration agentId={agent.id} />}
            </div>
          </form>
          {error && (
            <div className="shrink-0 border-t border-border px-6 py-2.5">
              <FieldError>{error}</FieldError>
            </div>
          )}
          <SheetFooter className="shrink-0 flex-row items-center justify-end gap-2 border-t border-border px-6 py-3.5">
            <SheetClose render={<Button variant="ghost" disabled={saving} />}>{t("Cancel")}</SheetClose>
            <Button type="submit" form={formId} disabled={!canSave}>
              {saving ? <Spinner aria-hidden /> : <Save aria-hidden />}
              {t(saving ? "Saving..." : "Save changes")}
            </Button>
          </SheetFooter>
        </SheetContent>
      </Sheet>
    </article>
  )
}
