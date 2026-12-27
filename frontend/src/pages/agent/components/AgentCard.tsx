import { useId, useRef, useState } from "react"
import type { FormEvent } from "react"
import { Bot, ChevronRight, Microscope, Settings2, SlidersHorizontal, Wrench, X } from "lucide-react"
import { Link } from "react-router"
import { toast } from "sonner"

import { updateAgent } from "@/api/agent"
import { AgentAvatar } from "@/components/common/AgentAvatar"
import { Badge } from "@/components/ui/badge"
import { Button, buttonVariants } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { useAuth } from "@/context/AuthContext"
import { useTranslation } from "@/i18n"
import { cn } from "@/lib/utils"
import { AgentConfiguration } from "@/pages/agent/components/AgentConfiguration"
import { Mcp } from "@/pages/agent/components/extensions/Mcp"
import type { Agent } from "@/types/agent"

const sections = [
  { key: "basic", label: "Basic information", icon: Bot },
  { key: "model", label: "Model settings", icon: SlidersHorizontal },
  { key: "tools", label: "Tool settings", icon: Wrench },
  { key: "skills", label: "Assigned skills", icon: Microscope },
  { key: "summary", label: "Summary settings", icon: Settings2 },
] as const

type Section = (typeof sections)[number]["key"]

export function AgentCard({
  agent,
  open,
  onOpenChange,
  onUpdated,
}: {
  agent: Agent
  open: boolean
  onOpenChange: (open: boolean) => void
  onUpdated: (updated: Agent) => void
}) {
  const { t } = useTranslation()
  const formId = useId()
  const nameInput = useRef<HTMLInputElement>(null)
  const { user } = useAuth()
  const [toolsVisited, setToolsVisited] = useState(false)
  const [mcpSaving, setMcpSaving] = useState(false)
  const [mcpDirty, setMcpDirty] = useState(false)
  const [confirmDiscard, setConfirmDiscard] = useState(false)
  const [section, setSection] = useState<Section>("basic")
  const [name, setName] = useState(agent.name)
  const [description, setDescription] = useState(agent.description)
  const [enabled, setEnabled] = useState(agent.enabled)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState("")
  const trimmedName = name.trim()
  const nameError = trimmedName.length === 0 ? t("Agent name cannot be empty") : ""
  const hasChanges = trimmedName !== agent.name || description !== agent.description || enabled !== agent.enabled
  const busy = saving || mcpSaving
  const canSave = hasChanges && !nameError && trimmedName.length <= 128 && !busy && !mcpDirty
  const scopeLabel = t(agent.internal_only ? "Internal" : "Public")

  function handleOpenChange(nextOpen: boolean) {
    if (busy) return
    if (!nextOpen && mcpDirty) {
      setConfirmDiscard(true)
      return
    }
    if (nextOpen) {
      setMcpDirty(false)
      setConfirmDiscard(false)
      setSection("basic")
      setToolsVisited(false)
      setName(agent.name)
      setDescription(agent.description)
      setEnabled(agent.enabled)
      setError("")
    }
    onOpenChange(nextOpen)
  }

  async function handleSave(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSave) return
    setSaving(true)
    setError("")
    try {
      const updated = await updateAgent(agent.id, { name: trimmedName, description, enabled })
      onUpdated(updated)
      onOpenChange(false)
      toast.success(t("Agent updated"))
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("Request failed"))
    } finally {
      setSaving(false)
    }
  }

  return (
    <article aria-label={agent.name} className="h-full">
      <Dialog open={open} onOpenChange={handleOpenChange}>
        <Card className="relative h-full cursor-pointer p-4 hover:border-input hover:bg-muted">
          <div className="flex min-w-0 items-center gap-2.5">
            <AgentAvatar seed={agent.id} className="size-10" />
            <div className="min-w-0 flex-1">
              <h3 className="truncate text-sm font-semibold">{agent.name}</h3>
              <p className="truncate font-mono text-xs text-muted-foreground">{agent.id}</p>
            </div>
            <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
              <span
                aria-hidden
                className={cn("size-2 rounded-full", agent.enabled ? "bg-success" : "bg-muted-foreground/35")}
              />
              {t(agent.enabled ? "Enabled" : "Disabled")}
            </span>
          </div>
          <p className="line-clamp-2 min-h-10 text-[13px] leading-5 break-words text-muted-foreground">
            {agent.description || t("No description")}
          </p>
          <div className="mt-auto flex min-h-6 items-center justify-between gap-2">
            <Badge variant="secondary" className="rounded-sm px-2 text-xs font-normal">{scopeLabel}</Badge>
            {agent.enabled && !agent.internal_only ? (
              <Link
                to={`/?agent_id=${encodeURIComponent(agent.id)}`}
                className={cn(buttonVariants({ variant: "ghost", size: "sm" }), "relative z-10 px-1 text-muted-foreground hover:text-primary")}
              >
                {t("Go to chat")}
                <ChevronRight aria-hidden className="size-3.5" />
              </Link>
            ) : (
              <span className="inline-flex items-center gap-1 text-xs text-muted-foreground group-hover/card:text-primary">
                {t("View details")}
                <ChevronRight aria-hidden className="size-3.5" />
              </span>
            )}
          </div>
          <DialogTrigger
            render={
              <Button
                variant="ghost"
                aria-label={t("View {{name}} details", { name: agent.name })}
                className="absolute inset-0 h-full w-full border-0 p-0 hover:bg-transparent focus-visible:ring-inset"
              />
            }
          />
        </Card>

        <DialogContent
          showCloseButton={false}
          initialFocus={nameInput}
          className="flex max-h-[calc(100dvh-24px)] w-[calc(100vw-24px)] max-w-[820px] flex-col gap-0 overflow-hidden bg-card p-0 text-card-foreground"
        >
          <DialogHeader className="shrink-0 flex-row flex-wrap items-center justify-between gap-2 px-4 pt-4 pb-2 md:px-6 md:pb-4">
            <DialogTitle className="min-w-0 flex-1 truncate text-[16px]">{agent.name}</DialogTitle>
            <DialogDescription className="sr-only">{t("Agent details")}</DialogDescription>
            {hasChanges && (
              <div className="order-last flex w-full justify-end gap-2 sm:order-none sm:w-auto">
                <DialogClose render={<Button variant="outline" disabled={busy} />}>{t("Cancel")}</DialogClose>
                <Button type="submit" form={formId} disabled={!canSave}>
                  {saving && <Spinner aria-hidden className="motion-reduce:animate-none" />}
                  {t(saving ? "Saving..." : "Save changes")}
                </Button>
              </div>
            )}
            <DialogClose render={<Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("Close")} />}>
              <X aria-hidden />
            </DialogClose>
          </DialogHeader>
          {mcpDirty && (hasChanges || section !== "tools") && (
            <div role="status" className="flex flex-wrap items-center justify-between gap-2 bg-muted px-4 py-2 text-xs md:px-6">
              {t("Save or revert your MCP changes first.")}
              {section !== "tools" && (
                <Button type="button" size="sm" variant="outline" onClick={() => setSection("tools")}>
                  {t("Review MCP changes")}
                </Button>
              )}
            </div>
          )}
          {error && (
            <div className="shrink-0 px-4 pb-2 md:px-6">
              <FieldError>{error}</FieldError>
            </div>
          )}
          <div className="grid h-[min(78dvh,680px)] min-h-0 grid-rows-[auto_minmax(0,1fr)] md:h-[min(72dvh,640px)] md:grid-cols-[160px_minmax(0,1fr)] md:grid-rows-1">
            <aside
              aria-label={t("Runtime configuration")}
              className="flex min-h-0 min-w-0 gap-1 overflow-auto p-2 md:flex-col"
            >
              {sections.map(({ key, label, icon: Icon }) => (
                <Button
                  key={key}
                  type="button"
                  variant="ghost"
                  aria-pressed={section === key}
                  aria-controls={formId}
                  onClick={() => {
                    setSection(key)
                    if (key === "tools") setToolsVisited(true)
                  }}
                  className={cn(
                    "h-auto min-h-[34px] justify-start px-2 py-1.5 text-left text-[13px] font-medium md:whitespace-normal",
                    section === key && "bg-foreground/[0.06] font-semibold hover:bg-foreground/[0.06]"
                  )}
                >
                  <Icon aria-hidden className="text-muted-foreground" />
                  {t(label)}
                </Button>
              ))}
            </aside>
            <form
              id={formId}
              className="min-h-0 min-w-0 overflow-y-auto overscroll-contain px-4 pt-3 pb-6 md:pr-6 md:pl-2"
              onSubmit={handleSave}
              aria-busy={busy}
            >
              {section === "basic" && (
                <div className="space-y-5">
                  <div className="flex items-center gap-4">
                    <AgentAvatar seed={agent.id} className="size-14 rounded-xl" />
                    <Field data-invalid={Boolean(nameError) || undefined} className="min-w-0 flex-1">
                      <FieldLabel htmlFor={`${formId}-name`}>{t("Agent name")}</FieldLabel>
                      <Input
                        id={`${formId}-name`}
                        ref={nameInput}
                        value={name}
                        onChange={(event) => setName(event.target.value)}
                        maxLength={128}
                        required
                        aria-invalid={Boolean(nameError) || undefined}
                        disabled={busy}
                      />
                      {nameError && <FieldError>{nameError}</FieldError>}
                    </Field>
                  </div>
                  <dl className="flex flex-wrap gap-x-8 gap-y-3 text-sm">
                    <div className="min-w-0 space-y-1">
                      <dt className="text-xs text-muted-foreground">{t("Agent ID")}</dt>
                      <dd className="font-mono text-xs break-all">{agent.id}</dd>
                    </div>
                    <div className="space-y-1">
                      <dt className="text-xs text-muted-foreground">{t("Visibility")}</dt>
                      <dd className="text-xs font-medium">{scopeLabel}</dd>
                    </div>
                  </dl>
                  <Field>
                    <FieldLabel htmlFor={`${formId}-description`}>{t("Description")}</FieldLabel>
                    <Textarea
                      id={`${formId}-description`}
                      value={description}
                      onChange={(event) => setDescription(event.target.value)}
                      rows={5}
                      className="field-sizing-fixed resize-y"
                      disabled={busy}
                    />
                  </Field>
                  <Field orientation="horizontal" className="border-t pt-4">
                    <FieldLabel htmlFor={`${formId}-enabled`} className="flex-1">{t("Enable agent")}</FieldLabel>
                    <Switch id={`${formId}-enabled`} checked={enabled} onCheckedChange={setEnabled} disabled={busy} />
                  </Field>
                </div>
              )}
              {open && <AgentConfiguration agentId={agent.id} section={section} />}
              {open && user?.is_admin && toolsVisited && (
                <div className="mt-5" hidden={section !== "tools"}>
                  <Mcp
                    isAdmin
                    agentId={agent.id}
                    onSavingChange={setMcpSaving}
                    onDirtyChange={setMcpDirty}
                    disabled={saving}
                  />
                </div>
              )}
            </form>
          </div>
          {confirmDiscard && (
            <Dialog open onOpenChange={setConfirmDiscard}>
              <DialogContent forceRenderOverlay className="max-w-[min(94vw,380px)]">
                <DialogHeader>
                  <DialogTitle>{t("Discard unsaved changes?")}</DialogTitle>
                  <DialogDescription>{t("Your unsaved changes will be lost.")}</DialogDescription>
                </DialogHeader>
                <DialogFooter>
                  <DialogClose render={<Button variant="outline" />}>{t("Cancel")}</DialogClose>
                  <Button variant="destructive" onClick={() => {
                    setConfirmDiscard(false)
                    setMcpDirty(false)
                    onOpenChange(false)
                  }}>{t("Discard changes")}</Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
          )}
        </DialogContent>
      </Dialog>
    </article>
  )
}
