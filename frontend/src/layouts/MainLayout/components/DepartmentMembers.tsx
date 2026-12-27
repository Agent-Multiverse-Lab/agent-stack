import { useEffect, useState } from "react"
import { ArrowLeft, ChevronLeft, ChevronRight, RefreshCw, UserPlus } from "lucide-react"
import { toast } from "sonner"

import {
  changeMember, listDepartmentMembers, membersPageSize,
  type Department, type DepartmentMember, type MemberAction, type MemberPage,
} from "@/api/departments"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { useTranslation } from "@/i18n"

type Change = { action: MemberAction; member: DepartmentMember }

export function DepartmentMembers({ department, onBack }: {
  department: Department
  onBack: () => void
}) {
  const { t } = useTranslation()
  const [query, setQuery] = useState({ q: "", page: 1, available: false })
  const [result, setResult] = useState<MemberPage>()
  const [failed, setFailed] = useState(false)
  const [change, setChange] = useState<Change>()
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState("")
  const { page, available } = query

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setResult(undefined)
    setFailed(false)
    const timer = window.setTimeout(async () => {
      try {
        const data = await listDepartmentMembers(department.id, query.q.trim(), page, available, signal)
        if (signal.aborted) return
        const last = Math.max(1, Math.ceil(data.total / membersPageSize))
        if (page > last) setQuery({ ...query, page: last })
        else setResult(data)
      } catch {
        if (!signal.aborted) setFailed(true)
      }
    }, query.q ? 250 : 0)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [department.id, page, available, query])

  function confirm(member: DepartmentMember, action: MemberAction) {
    setChange({ member, action })
    setError("")
  }

  async function save() {
    if (!change || saving) return
    setSaving(true)
    try {
      await changeMember(department.id, change.member.id, change.action)
      setChange(undefined)
      toast.success(t("Department membership updated"))
      setQuery({ ...query })
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("Failed to save"))
    } finally {
      setSaving(false)
    }
  }

  const actions = {
    add: t("Add member"), remove: t("Remove"), promote: t("Make administrator"), demote: t("Revoke administrator"),
  }
  const messages = {
    add: t("The member gains access to knowledge bases shared with this department."),
    remove: t("This removes department membership and its grants. The account and independent knowledge roles are kept."),
    promote: t("This grants knowledge administrator access while the department is active. Site permissions stay unchanged."),
    demote: t("This revokes the department grant. Independent knowledge roles are kept."),
  }

  return (
    <div className="grid min-w-0 gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="ghost" size="icon-sm" onClick={onBack} aria-label={t("Back to departments")}><ArrowLeft aria-hidden /></Button>
        <h3 className="flex-1 text-sm font-medium wrap-anywhere">{t("Members of {{name}}", { name: department.name })}</h3>
        {department.is_active && <Button variant="outline" size="sm" onClick={() => setQuery({ q: "", page: 1, available: !available })}>
          <UserPlus aria-hidden />{available ? t("View members") : t("Add member")}
        </Button>}
      </div>
      <p className="text-xs leading-5 text-muted-foreground">
        {available ? t("Only active, unassigned accounts are shown. Remove a member from their old department before adding them here.")
          : department.is_active ? t("Department administrators receive knowledge administrator access. Separate knowledge roles are shown alongside membership.")
          : t("This department is disabled. Department access and administrator grants are suspended.")}
      </p>
      <div className="flex gap-2">
        <Input type="search" maxLength={255} aria-label={t("Search by email or user ID")}
          placeholder={t("Search by email or user ID")} value={query.q}
          onChange={event => setQuery({ ...query, q: event.target.value, page: 1 })} />
        <Button variant="outline" size="icon" aria-label={t("Refresh")} disabled={!failed && !result}
          onClick={() => setQuery({ ...query })}><RefreshCw aria-hidden /></Button>
      </div>
      {failed ? (
        <div role="alert" className="flex items-center gap-2 text-sm text-destructive">
          {t("Unable to load users.")}
          <Button variant="outline" size="sm" onClick={() => setQuery({ ...query })}>{t("Retry")}</Button>
        </div>
      ) : !result ? (
        <p role="status" className="text-sm text-muted-foreground">{t("Loading…")}</p>
      ) : !result.items.length ? (
        <p role="status" className="py-8 text-center text-sm text-muted-foreground">{t("No matching users")}</p>
      ) : (
        <>
          <ul className="divide-y">
            {result.items.map(member => {
              const grant = member.is_department_admin ? "demote" : "promote"
              return (
                <li key={member.id} className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm">
                  <div className="min-w-0 wrap-anywhere">
                    <p className="font-medium">{member.email}</p>
                    <p className="font-mono text-xs text-muted-foreground">{member.uid}</p>
                    <p className="mt-1 flex flex-wrap gap-x-2 text-xs text-muted-foreground">
                      {!available && <span>{t(member.is_department_admin ? "Department administrator" : "Member")}</span>}
                      {!member.is_active && <span>{t("Inactive")}</span>}
                      {member.knowledge_role !== "user" && (
                        <span>{t("Independent knowledge role · {{role}}", { role: member.knowledge_role })}</span>
                      )}
                    </p>
                  </div>
                  {available ? (
                    <Button variant="outline" size="sm" onClick={() => confirm(member, "add")}>{t("Add member")}</Button>
                  ) : (
                    <div className="flex flex-wrap gap-2">
                      <Button variant="outline" size="sm" onClick={() => confirm(member, grant)}
                        disabled={grant === "promote" && (!member.is_active || !department.is_active)}>
                        {actions[grant]}
                      </Button>
                      <Button variant="ghost" className="text-destructive" size="sm"
                        onClick={() => confirm(member, "remove")}>{t("Remove")}</Button>
                    </div>
                  )}
                </li>
              )
            })}
          </ul>
          <div className="flex items-center justify-end gap-2 text-xs text-muted-foreground">
            {t("{{count}} accounts", { count: result.total })}
            <Button variant="outline" size="icon-sm" disabled={page <= 1} aria-label={t("Previous page")}
              onClick={() => setQuery({ ...query, page: page - 1 })}><ChevronLeft aria-hidden /></Button>
            {t("Page {{page}}", { page })}
            <Button variant="outline" size="icon-sm" disabled={page * membersPageSize >= result.total} aria-label={t("Next page")}
              onClick={() => setQuery({ ...query, page: page + 1 })}><ChevronRight aria-hidden /></Button>
          </div>
        </>
      )}
      {change && (
        <Dialog open onOpenChange={open => { if (!open && !saving) setChange(undefined) }}>
          <DialogContent showCloseButton={false} forceRenderOverlay overlayClassName="z-[110]" className="z-[111] w-[90vw] max-w-md">
            <DialogTitle className="text-base wrap-anywhere">{actions[change.action]} · {change.member.email}</DialogTitle>
            <DialogDescription>{messages[change.action]}</DialogDescription>
            {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
            <DialogFooter>
              <Button variant="outline" disabled={saving} onClick={() => setChange(undefined)}>{t("Cancel")}</Button>
              <Button variant={change.action === "remove" || change.action === "demote" ? "destructive" : "default"}
                disabled={saving} onClick={save}>{saving ? t("Saving…") : actions[change.action]}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </div>
  )
}
