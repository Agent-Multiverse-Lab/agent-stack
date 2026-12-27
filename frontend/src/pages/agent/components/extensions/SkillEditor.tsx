import { useEffect, useState } from "react"
import { DownloadIcon, Trash2Icon } from "lucide-react"

import { ApiError } from "@/api/client"
import { confirmSkill, exportSkill, getSkill, removeSkill, updateSkill, type SkillDetail, type SkillDraft } from "@/api/skill"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { SkillFiles } from "./SkillFiles"
import { Label } from "@/components/ui/label"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import type { Agent } from "@/types/agent"

interface Props {
  item: SkillDraft | SkillDetail
  agents: Agent[]
  isAdmin: boolean
  defaultAgentId?: string
  onReload: (skill: SkillDetail) => void
  onClose: () => void
  onSaved: () => void
}

export function SkillEditor({ item, agents, isAdmin, defaultAgentId, onReload, onClose, onSaved }: Props) {
  const { t } = useTranslation()
  const installed = "revision" in item ? item : null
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
  const [isConflict, setIsConflict] = useState(false)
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
    else onClose()
  }

  async function submit(action: () => Promise<void>) {
    setIsBusy(true)
    setError("")
    try {
      await action()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Request failed"))
      if (cause instanceof ApiError && cause.status === 409 && installed) setIsConflict(true)
    } finally {
      setIsBusy(false)
    }
  }

  async function save() {
    if ("id" in item) {
      await confirmSkill(item.id, isShared, { enabled: isEnabled, agent_slugs: roles, allowed_uids: allowed })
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
            {item.slug}
            {item.version && <Badge variant="secondary">{item.version}</Badge>}
            {!canEdit && <Badge variant="outline">{t("Read only")}</Badge>}
          </DialogTitle>
          <DialogDescription className="line-clamp-2 break-words">{item.description}</DialogDescription>
        </DialogHeader>
        <div className="min-h-0 space-y-4 overflow-y-auto px-1 pb-1">
          {"expires_at" in item && (
            <p className="text-xs text-muted-foreground">
              {t("Review the package before installing. Draft expires at {{time}}.", { time: new Date(item.expires_at).toLocaleString() })}
            </p>
          )}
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
          {installed ? (
            <SkillFiles skill={installed} isBusy={isBusy} canEdit={canEdit} changes={changes} onChange={setChanges}
              onDiscardFile={(path, discard) => setConfirmation({ path, discard })} />
          ) : (
            <>
              <Label className="block space-y-2 text-sm font-medium">
                <span>SKILL.md</span>
                <Textarea className="h-48 resize-y font-mono text-xs font-normal leading-relaxed field-sizing-fixed"
                  readOnly value={item.content} />
              </Label>
              {item.files.length > 0 && (
                <div className="space-y-1 text-xs text-muted-foreground">
                  <h3>{t("Package files ({{count}})", { count: item.files.length })}</h3>
                  <ul className="max-h-32 overflow-y-auto font-mono">
                    {item.files.map((path) => <li className="break-all" key={path}>{path}</li>)}
                  </ul>
                </div>
              )}
            </>
          )}
        </div>
        {error && <div className="flex items-center justify-between gap-2 text-sm text-destructive" role="alert">
          {error}
          {isConflict && <Button variant="outline" disabled={isBusy} onClick={() => {
            if (isDirty) setConfirmation("reload")
            else void submit(async () => onReload(await getSkill(item.slug)))
          }}>{t("Reload from server")}</Button>}
        </div>}
        <DialogFooter className="flex-wrap items-center">
          {installed && (
            <div className="mr-auto flex gap-2">
              <Button variant="outline" disabled={isBusy} onClick={() => void submit(() => exportSkill(item.slug))}>
                <DownloadIcon aria-hidden="true" />{t("Export ZIP")}
              </Button>
              {canEdit && <Button variant="destructive" size="icon" aria-label={t("Delete skill")}
                disabled={isBusy || isConflict} onClick={() => setConfirmation("delete")}>
                <Trash2Icon aria-hidden="true" />
              </Button>}
            </div>
          )}
          <Button variant="outline" onClick={dismiss} disabled={isBusy}>{t(canEdit ? "Cancel" : "Close")}</Button>
          {canEdit && <Button onClick={() => void submit(save)}
            disabled={isBusy || isConflict || (!!installed && !isDirty)}>
            {t(installed ? "Save changes" : "Confirm installation")}
          </Button>}
        </DialogFooter>
        {confirmation && <Dialog open onOpenChange={(open) => { if (!open) setConfirmation(null) }}>
          <DialogContent overlayClassName="z-[120]" className="z-[121] max-w-sm" forceRenderOverlay>
            <DialogTitle>{t(confirmation === "delete" ? "Delete skill" : "Discard changes")}</DialogTitle>
            <DialogDescription>
              {confirmation === "delete" ? t("Delete {{name}} and remove it from all assigned agents?", { name: item.slug })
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
                else if (confirmation === "reload") void submit(async () => onReload(await getSkill(item.slug)))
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
