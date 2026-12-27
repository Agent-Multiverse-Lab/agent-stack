import { useEffect, useRef, useState } from "react"
import { DownloadIcon, Trash2Icon } from "lucide-react"

import { ApiError } from "@/api/client"
import { confirmSkill, exportSkill, getSkill, removeSkill, updateSkill, type SkillDetail } from "@/api/skill"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { SkillFiles } from "./SkillFiles"
import { SkillNavigationGuard } from "./SkillNavigationGuard"
import { Label } from "@/components/ui/label"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { SkillInstallPreview, type SkillUpload } from "./SkillInstallPreview"
import { useTranslation } from "@/i18n"
import type { Agent } from "@/types/agent"
import { SkillHistory } from "./SkillHistory"

interface Props {
  item: SkillUpload[] | SkillDetail
  existingSlugs: string[]
  onPrepare: (file: File) => Promise<SkillUpload>
  agents: Agent[]
  isAdmin: boolean
  defaultAgentId?: string
  onReload: (skill: SkillDetail) => void
  onClose: () => void
  onSaved: () => void
}

export function SkillEditor({ item, agents, isAdmin, defaultAgentId, existingSlugs, onPrepare, onReload, onClose, onSaved }: Props) {
  const { t } = useTranslation()
  const installed = Array.isArray(item) ? null : item
  const [uploads, setUploads] = useState(() => Array.isArray(item) ? item : [])
  const active = useRef(false)
  useEffect(() => {
    active.current = true
    return () => { active.current = false }
  }, [])
  const review = uploads.map((entry) => {
    const slug = entry.draft?.slug
    let conflict: string | undefined
    if (slug && !entry.installed) {
      if (existingSlugs.includes(slug) || uploads.some((other) => other.installed && other.draft?.slug === slug)) {
        conflict = t("Already installed. This package will be skipped.")
      } else if (uploads.some((other) => other !== entry && other.draft?.slug === slug)) {
        conflict = t("Duplicate skill name. Remove one package to continue.")
      }
    }
    return { ...entry, conflict }
  })
  const ready = review.filter((entry) => entry.draft && !entry.installed && !entry.conflict)
  const hasInstalled = uploads.some((entry) => entry.installed)
  const canEdit = !installed || (installed.can_manage && installed.source_type !== "builtin")
  const [changes, setChanges] = useState(new Map<string, string>())
  const [isEnabled, setIsEnabled] = useState(installed?.enabled ?? true)
  const [isShared, setIsShared] = useState(installed?.visibility === "shared")
  const [isRestricted, setIsRestricted] = useState(installed?.allowed_uids != null)
  const [users, setUsers] = useState(installed?.allowed_uids?.join(", ") ?? "")
  const [roles, setRoles] = useState(() => {
    if (installed) return installed.agent_slugs
    const entry = agents.find((agent) => agent.id === defaultAgentId)
      ?? agents.find((agent) => agent.enabled && !agent.internal_only)
    return entry ? [entry.id] : []
  })
  const [isBusy, setIsBusy] = useState(false)
  const [error, setError] = useState("")
  const [conflictMessage, setConflictMessage] = useState("")
  const isConflict = !!conflictMessage
  const [confirmation, setConfirmation] = useState<"delete" | "discard" | "reload" | { path: string; discard: () => void } | null>(null)
  const allowed = isShared && isRestricted ? users.split(/[,，\s]+/).filter(Boolean) : null
  const rolesChanged = installed && JSON.stringify(roles) !== JSON.stringify(installed.agent_slugs)
  const accessChanged = installed && JSON.stringify(allowed) !== JSON.stringify(installed.allowed_uids)
  const isDirty = !!installed && (changes.size > 0 || isEnabled !== installed.enabled || rolesChanged || accessChanged)

  useEffect(() => {
    if (!isDirty) return
    function warn(event: BeforeUnloadEvent) {
      event.preventDefault()
      event.returnValue = true
    }
    window.addEventListener("beforeunload", warn)
    return () => window.removeEventListener("beforeunload", warn)
  }, [isDirty])

  function dismiss() {
    if (isBusy) return
    if (isDirty) setConfirmation("discard")
    else if (hasInstalled) onSaved()
    else onClose()
  }

  async function submit(action: () => Promise<void>) {
    setIsBusy(true)
    setError("")
    try {
      await action()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Request failed"))
      if (cause instanceof ApiError && cause.status === 409 && installed) setConflictMessage(cause.message || t("Request failed"))
    } finally {
      setIsBusy(false)
    }
  }

  async function save() {
    if (Array.isArray(item)) {
      const results = [...uploads]
      for (const entry of ready) {
        if (!active.current || !entry.draft) return
        const index = results.findIndex((value) => value.file === entry.file)
        try {
          await confirmSkill(entry.draft.id, isShared, { enabled: isEnabled, agent_slugs: roles, allowed_uids: allowed })
          results[index] = { ...entry, installed: true, error: undefined }
        } catch (cause) {
          results[index] = { ...entry, error: cause instanceof Error ? cause.message : t("Request failed") }
        }
        if (!active.current) return
        setUploads([...results])
      }
      if (results.some((entry) => !entry.installed)) return
    } else {
      const files = new Map(changes)
      files.delete("SKILL.md")
      await updateSkill(item, {
        ...(isEnabled !== item.enabled && { enabled: isEnabled }),
        ...(rolesChanged && { agent_slugs: roles }),
        ...(accessChanged && { allowed_uids: allowed }),
        ...(changes.has("SKILL.md") && { content: changes.get("SKILL.md") }),
        ...(files.size > 0 && { files: Object.fromEntries(files) }),
      })
    }
    onSaved()
  }

  return (
    <Dialog open onOpenChange={(open, event) => {
      if (!open) {
        event.cancel()
        dismiss()
      }
    }}>
      <DialogContent className="z-[111] flex max-h-[86dvh] w-[820px] max-w-[94vw] flex-col gap-4"
        overlayClassName="z-[110]" forceRenderOverlay>
        <DialogHeader className="pr-7">
          <DialogTitle className="flex items-center gap-2 break-all">
            {installed?.slug ?? (uploads.length === 1 ? uploads[0].draft?.slug : undefined) ?? t("Review skill packages")}
            {installed?.version && <Badge variant="secondary">{installed.version}</Badge>}
            {!canEdit && <Badge variant="outline">{t("Read only")}</Badge>}
          </DialogTitle>
          <DialogDescription className="line-clamp-2 break-words">
            {installed?.description ?? t("Ready to install {{ready}} of {{total}} packages using the settings below.", {
              ready: ready.length, total: uploads.length,
            })}
          </DialogDescription>
        </DialogHeader>
        <div className="min-h-0 space-y-4 overflow-y-auto px-1 pb-1">
          {!installed && <SkillInstallPreview items={review} isBusy={isBusy}
            onRemove={(file) => setUploads((old) => old.filter((entry) => entry.file !== file))}
            onRetry={(file, replacement) => void submit(async () => {
              const next = await onPrepare(replacement ?? file)
              setUploads((old) => old.map((entry) => entry.file === file ? next : entry))
            })} />}
          <div className="flex items-center justify-between">
            <Label className="flex items-center gap-2 text-sm">
              <Switch size="sm" checked={isEnabled} disabled={!canEdit || isBusy} onCheckedChange={setIsEnabled} />
              {t("Enabled")}
            </Label>
            {isAdmin && !installed ? (
              <Label className="flex items-center gap-2 text-sm">
                <Checkbox checked={isShared} onCheckedChange={setIsShared} disabled={isBusy} />
                {t("Install as shared skill")}
              </Label>
            ) : <Badge variant="outline">{t(isShared ? "Shared skill" : "Personal skill")}</Badge>}
          </div>
          {isShared && canEdit && (
            <div className="space-y-2">
              <Label className="flex items-center gap-2 text-sm">
                <Checkbox checked={isRestricted} onCheckedChange={setIsRestricted} disabled={isBusy} />
                {t("Limit access to selected users")}
              </Label>
              {isRestricted ? (
                <Input disabled={isBusy} value={users} aria-label={t("Allowed user IDs")}
                  placeholder={t("User IDs separated by commas")} onChange={(e) => setUsers(e.target.value)} />
              ) : <p className="text-xs text-muted-foreground">{t("All signed-in users can use this skill when enabled.")}</p>}
            </div>
          )}
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">{t("Assigned agents")}</legend>
            <div className="grid grid-cols-2 gap-2">
              {agents.map((agent) => (
                <Label key={agent.id} className="flex min-w-0 items-center gap-2 text-sm">
                  <Checkbox disabled={isBusy || !canEdit} checked={roles.includes(agent.id)} onCheckedChange={(checked) =>
                    setRoles((old) => checked ? [...old, agent.id] : old.filter((role) => role !== agent.id))} />
                  <span className="truncate">{agent.name}</span>
                  {!agent.enabled && <Badge variant="outline">{t("Disabled")}</Badge>}
                </Label>
              ))}
            </div>
            {!roles.length && <p className="text-xs text-muted-foreground">{t("No agents assigned")}</p>}
          </fieldset>
          {installed && (
            <SkillFiles skill={installed} isBusy={isBusy} canEdit={canEdit} changes={changes} onChange={setChanges}
              onDiscardFile={(path, discard) => setConfirmation({ path, discard })} />
          )}
          {installed?.can_manage && installed.source_type !== "builtin" && (
            <SkillHistory item={installed} isDirty={!!isDirty} isBusy={isBusy} isConflict={isConflict}
              onSubmit={submit} onRestored={onSaved} />
          )}
        </div>
        {(error || isConflict) && <div className="flex items-center justify-between gap-2 text-sm text-destructive" role="alert">
          {error || conflictMessage}
          {isConflict && installed && <Button variant="outline" disabled={isBusy} onClick={() => {
            if (isDirty) setConfirmation("reload")
            else void submit(async () => onReload(await getSkill(installed.slug)))
          }}>{t("Reload from server")}</Button>}
        </div>}
        <DialogFooter className="flex-wrap items-center">
          {installed && (
            <div className="mr-auto flex gap-2">
              <Button variant="outline" disabled={isBusy} onClick={() => void submit(() => exportSkill(installed.slug))}>
                <DownloadIcon aria-hidden="true" />{t("Export ZIP")}
              </Button>
              {canEdit && <Button variant="destructive" size="icon" aria-label={t("Delete skill")}
                disabled={isBusy || isConflict} onClick={() => setConfirmation("delete")}>
                <Trash2Icon aria-hidden="true" />
              </Button>}
            </div>
          )}
          <Button variant="outline" onClick={dismiss} disabled={isBusy}>{t(canEdit && !hasInstalled ? "Cancel" : "Close")}</Button>
          {canEdit && <Button onClick={() => void submit(save)}
            disabled={isBusy || isConflict || (installed ? !isDirty : !ready.length)}>
            {t(installed ? "Save changes" : "Confirm installation")}
          </Button>}
        </DialogFooter>
        {isDirty && <SkillNavigationGuard isBusy={isBusy} />}
        {confirmation && installed && <Dialog open onOpenChange={(open) => { if (!open) setConfirmation(null) }}>
          <DialogContent overlayClassName="z-[120]" className="z-[121] max-w-sm" forceRenderOverlay>
            <DialogTitle>{t(confirmation === "delete" ? "Delete skill" : "Discard changes")}</DialogTitle>
            <DialogDescription>
              {confirmation === "delete" ? t("Delete {{name}} and remove it from all assigned agents?", { name: installed.slug })
                : typeof confirmation === "object" ? t("Discard unsaved changes to {{path}}?", { path: confirmation.path })
                : t("Your unsaved changes will be lost.")}
            </DialogDescription>
            <DialogFooter>
              <Button variant="outline" onClick={() => setConfirmation(null)}>{t("Cancel")}</Button>
              <Button variant="destructive" onClick={() => {
                setConfirmation(null)
                if (confirmation === "delete" && installed) void submit(async () => {
                  await removeSkill(installed)
                  onSaved()
                })
                else if (confirmation === "reload") void submit(async () => onReload(await getSkill(installed.slug)))
                else if (typeof confirmation === "object") confirmation.discard()
                else onClose()
              }}>{t(confirmation === "delete" ? "Delete" : "Discard changes")}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>}
      </DialogContent>
    </Dialog>
  )
}
