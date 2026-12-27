import { useEffect, useRef, useState } from "react"

import { listSkills, removeSkill, updateSkill, type SkillSummary } from "@/api/skill"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Label } from "@/components/ui/label"
import { useTranslation } from "@/i18n"
import type { Agent } from "@/types/agent"

interface Props {
  skills: SkillSummary[]
  agents: Agent[]
  onUpdate: (updated: Map<string, SkillSummary>, deleted: Set<string>) => void
  onRefresh: (skills: SkillSummary[]) => void
  onClose: () => void
}

type Action = "Enable skills" | "Disable skills" | "Assign to agents" | "Delete shared skills"
type Result = { updated: number; failures: Map<string, string> }

function toggle(values: string[], id: string) {
  return values.includes(id) ? values.filter((value) => value !== id) : [...values, id]
}

export function SkillBatch({ skills, agents, onUpdate, onRefresh, onClose }: Props) {
  const { t } = useTranslation()
  const [selected, setSelected] = useState<string[]>([])
  const [roles, setRoles] = useState<string[]>([])
  const [action, setAction] = useState<Action | null>(null)
  const [isBusy, setIsBusy] = useState(false)
  const [result, setResult] = useState<Result | null>(null)
  const [pendingDelete, setPendingDelete] = useState<SkillSummary[] | null>(null)
  const [notice, setNotice] = useState("")
  const active = useRef(false)
  useEffect(() => {
    active.current = true
    return () => { active.current = false }
  }, [])

  const assigned = roles.filter((role) => agents.some((agent) => agent.id === role))
  const checked = skills.filter((skill) => selected.includes(skill.slug))
  const deleting = action === "Delete shared skills"
  const targets = checked.filter((skill) => {
    if (deleting) return skill.visibility === "shared"
    if (action === "Assign to agents") return assigned.some((role) => !skill.agent_slugs.includes(role))
    return action && skill.enabled !== (action === "Enable skills")
  })
  const shared = targets.filter((skill) => skill.visibility === "shared").length

  async function apply() {
    const pending = deleting ? pendingDelete : targets
    if (isBusy || !action || !pending?.length) return
    setPendingDelete(null)
    setIsBusy(true)
    setNotice("")
    const updated = new Map<string, SkillSummary>()
    const failures = new Map<string, string>()
    const deleted = new Set<string>()
    for (const skill of pending) {
      if (!active.current) return
      try {
        if (deleting) {
          await removeSkill(skill)
          deleted.add(skill.slug)
          continue
        }
        const patch = action === "Assign to agents"
          ? { agent_slugs: [...new Set([...skill.agent_slugs, ...assigned])] }
          : { enabled: action === "Enable skills" }
        updated.set(skill.slug, await updateSkill(skill, patch))
      } catch (cause) {
        failures.set(skill.slug, cause instanceof Error ? cause.message : t("Request failed"))
      }
    }
    if (!active.current) return
    onUpdate(updated, deleted)
    setResult({ updated: updated.size + deleted.size, failures })
    setIsBusy(false)
  }

  async function reviewFailed() {
    if (!result || isBusy) return
    setIsBusy(true)
    setNotice("")
    try {
      const latest = await listSkills()
      if (!active.current) return
      onRefresh(latest)
      setSelected([...result.failures.keys()])
      setResult(null)
      setNotice(t("Review the latest assignments. Only failed skills you can still manage are selected."))
    } catch (cause) {
      setNotice(cause instanceof Error ? cause.message : t("Request failed"))
    } finally {
      if (active.current) setIsBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open, event) => {
      if (open) return
      if (isBusy) event.cancel()
      else onClose()
    }}>
      <DialogContent className="z-[111] flex max-h-[86dvh] w-[680px] max-w-[94vw] flex-col gap-4"
        overlayClassName="z-[110]" showCloseButton={!isBusy} forceRenderOverlay>
        <DialogHeader className="pr-7">
          <DialogTitle>{t("Manage skills in bulk")}</DialogTitle>
          <DialogDescription>
            {t("Only skills you can manage in the current results are listed. Unchanged skills are skipped.")}
          </DialogDescription>
        </DialogHeader>
        <div className="min-h-0 space-y-4 overflow-y-auto px-1 pb-1" aria-busy={isBusy}>
          {notice && <p role={result ? "alert" : "status"} className="text-sm text-muted-foreground">{notice}</p>}
          {result ? (
            <>
              <p role="status">{t(deleting ? "Deleted {{updated}} · Failed {{failed}}" : "Updated {{updated}} · Failed {{failed}}", {
                updated: result.updated, failed: result.failures.size,
              })}</p>
              {result.failures.size > 0 && (
                <ul role="alert" className="space-y-1 break-words text-sm text-destructive">
                  {[...result.failures].map(([slug, reason]) => <li key={slug}><strong>{slug}</strong> · {reason}</li>)}
                </ul>
              )}
            </>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <Badge className="mr-auto">{t("Selected skills ({{count}})", { count: checked.length })}</Badge>
                <Button size="sm" variant="ghost" disabled={isBusy} onClick={() => setSelected(skills.map((skill) => skill.slug))}>
                  {t("Select all skills")}
                </Button>
                <Button size="sm" variant="ghost" disabled={isBusy}
                  onClick={() => setSelected(skills.map((skill) => skill.slug).filter((slug) => !selected.includes(slug)))}>
                  {t("Invert selection")}
                </Button>
                <Button size="sm" variant="ghost" disabled={isBusy || !checked.length} onClick={() => setSelected([])}>
                  {t("Clear selection")}
                </Button>
              </div>
              <div className="max-h-60 divide-y overflow-y-auto rounded-lg border px-3">
                {skills.map((skill) => (
                  <Label key={skill.slug} className="flex items-center gap-3 py-3">
                    <Checkbox checked={selected.includes(skill.slug)} disabled={isBusy}
                      onCheckedChange={() => setSelected(toggle(selected, skill.slug))} />
                    <span className="flex min-w-0 flex-1 flex-col gap-1">
                      <span className="break-words">{skill.name}</span>{" "}
                      <span className="text-xs leading-relaxed font-normal break-words text-muted-foreground">
                        {skill.agent_slugs.map((id) => agents.find((agent) => agent.id === id)?.name ?? id).join(" · ") || t("No agents assigned")}
                      </span>
                    </span>{" "}
                    <Badge variant="outline">{t(skill.visibility === "shared" ? "Shared skill" : "Personal skill")}</Badge>{" "}
                    <Badge variant="secondary">{t(skill.enabled ? "Enabled" : "Disabled")}</Badge>
                  </Label>
                ))}
              </div>
              <div className="flex flex-wrap gap-2">
                {(["Enable skills", "Disable skills", "Assign to agents"] as const).map((value) => (
                  <Button key={value} variant={value === action ? "secondary" : "outline"} aria-pressed={value === action}
                    disabled={isBusy || (value === "Assign to agents" && !agents.length)}
                    onClick={() => setAction(value)}>{t(value)}</Button>
                ))}
                {skills.some((skill) => skill.visibility === "shared") &&
                  <Button variant="destructive" aria-pressed={deleting} disabled={isBusy}
                    onClick={() => setAction("Delete shared skills")}>{t("Delete shared skills")}</Button>}
              </div>
              {deleting && <p className="text-sm text-destructive">{t("Only selected shared skills will be deleted. Personal skills are kept.")}</p>}
              {action === "Assign to agents" && (
                <div className="space-y-2">
                  <p className="text-xs text-muted-foreground">{t("Existing agent assignments and access restrictions are kept.")}</p>
                  <div className="grid max-h-36 grid-cols-2 gap-3 overflow-y-auto p-1">
                    {agents.map((agent) => (
                      <Label key={agent.id} className="min-w-0">
                        <Checkbox checked={roles.includes(agent.id)} disabled={isBusy}
                          onCheckedChange={() => setRoles(toggle(roles, agent.id))} />
                        <span className="truncate">{agent.name}</span>
                        {!agent.enabled && <Badge variant="outline">{t("Disabled")}</Badge>}
                      </Label>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
        {shared > 0 && !result && (
          <p role="status" className="text-sm">
            {t("Shared skills affected ({{count}}). Changes apply to everyone with access.", { count: shared })}
          </p>
        )}
        <DialogFooter className="flex-wrap">
          <Button variant="outline" disabled={isBusy} onClick={onClose}>{t(result ? "Close" : "Cancel")}</Button>
          {result ? result.failures.size > 0 && (
            <Button disabled={isBusy} onClick={() => void reviewFailed()}>{t("Review failed skills")}</Button>
          ) : deleting ? (
            <Button variant="destructive" disabled={isBusy || !targets.length} onClick={() => setPendingDelete(targets)}>
              {t("Review deletion ({{count}})", { count: targets.length })}
            </Button>
          ) : (
            <Button disabled={isBusy || !targets.length} onClick={() => void apply()}>
              {isBusy ? t("Saving...") : t("Apply changes ({{count}})", { count: targets.length })}
            </Button>
          )}
        </DialogFooter>
        {pendingDelete && (
          <Dialog open onOpenChange={(open) => { if (!open) setPendingDelete(null) }}>
            <DialogContent overlayClassName="z-[120]" className="z-[121] max-w-md" forceRenderOverlay>
              <DialogTitle>{t("Permanently delete shared skills ({{count}})?", { count: pendingDelete.length })}</DialogTitle>
              <DialogDescription>
                {t("All users will lose access and these skills will be removed from every assigned agent. This cannot be undone.")}
              </DialogDescription>
              <ul className="max-h-56 space-y-1 overflow-y-auto break-words font-mono text-xs">
                {pendingDelete.map((skill) => <li key={skill.slug}>{skill.slug}</li>)}
              </ul>
              <DialogFooter>
                <Button variant="outline" onClick={() => setPendingDelete(null)}>{t("Cancel")}</Button>
                <Button variant="destructive" onClick={() => void apply()}>{t("Delete")}</Button>
              </DialogFooter>
            </DialogContent>
          </Dialog>
        )}
      </DialogContent>
    </Dialog>
  )
}
