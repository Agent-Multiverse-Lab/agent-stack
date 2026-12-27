import { useEffect, useState } from "react"
import { Building2, Pencil, Plus, Power, RefreshCw, Trash2, Users } from "lucide-react"
import { toast } from "sonner"

import {
  createDepartment, deleteDepartment, listDepartments, setDepartmentActive, updateDepartment,
  type Department,
} from "@/api/departments"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import { DepartmentMembers } from "./DepartmentMembers"

type Action = { kind: "create"; row?: undefined } | { kind: "edit" | "status" | "delete"; row: Department }

export function SettingsDepartments() {
  const { t } = useTranslation()
  const [rows, setRows] = useState<Department[]>()
  const [failed, setFailed] = useState(false)
  const [revision, setRevision] = useState(0)
  const [action, setAction] = useState<Action>()
  const [selected, setSelected] = useState<Department>()
  const [query, setQuery] = useState("")

  useEffect(() => {
    const controller = new AbortController()
    setRows(undefined)
    setFailed(false)
    listDepartments(controller.signal).then(items => {
      if (!controller.signal.aborted) setRows(items)
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [revision])

  function reload() {
    setRevision(value => value + 1)
  }

  if (selected) return <DepartmentMembers department={selected} onBack={() => { setSelected(undefined); reload() }} />

  const filter = query.trim().toLocaleLowerCase()
  const visible = rows?.filter(row => [row.name, row.description].some(text => text.toLocaleLowerCase().includes(filter)))

  return (
    <div className="grid min-w-0 gap-3">
      <p className="text-sm leading-5 text-muted-foreground">
        {t("Manage membership and access to knowledge bases shared with each department.")}
      </p>
      <div className="flex flex-wrap gap-2">
        <Input type="search" className="min-w-32 flex-1" value={query} aria-label={t("Search departments")}
          placeholder={t("Search departments")} onChange={event => setQuery(event.target.value)} />
        <Button variant="outline" size="icon" aria-label={t("Refresh")} onClick={reload} disabled={!rows && !failed}>
          <RefreshCw aria-hidden />
        </Button>
        <Button onClick={() => setAction({ kind: "create" })}><Plus aria-hidden />{t("Add department")}</Button>
      </div>
      {failed ? (
        <div role="alert" className="flex items-center gap-2 text-sm text-destructive">
          {t("Unable to load departments.")}
          <Button size="sm" variant="outline" onClick={reload}>{t("Retry")}</Button>
        </div>
      ) : !visible ? (
        <p role="status" className="text-sm text-muted-foreground">{t("Loading…")}</p>
      ) : !visible.length ? (
        <p role="status" className="py-8 text-center text-sm text-muted-foreground">
          {t(filter ? "No matching departments" : "No departments yet")}
        </p>
      ) : (
        <Table className="min-w-[540px]">
          <TableHeader>
            <TableRow>
              <TableHead>{t("Department")}</TableHead>
              <TableHead>{t("Members")}</TableHead>
              <TableHead>{t("Knowledge bases")}</TableHead>
              <TableHead>{t("Status")}</TableHead>
              <TableHead className="text-right">{t("Actions")}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {visible.map(row => {
              const blocked = row.id === 1 || row.user_count > 0 || row.knowledge_count > 0
              const statusLabel = t(row.is_active ? "Disable {{name}}" : "Enable {{name}}", { name: row.name })
              return (
                <TableRow key={row.id}>
                  <TableCell className="min-w-32 wrap-anywhere">
                    <div className="flex items-center gap-2 font-medium"><Building2 className="size-4 shrink-0" aria-hidden />{row.name}</div>
                    <p className="mt-1 text-xs whitespace-pre-wrap text-muted-foreground">{row.description || "—"}</p>
                  </TableCell>
                  <TableCell>
                    <Button size="sm" variant="outline" aria-label={t("Members of {{name}}", { name: row.name })}
                      title={t("Manage members")} onClick={() => setSelected(row)}>
                      <Users aria-hidden />{row.user_count}
                    </Button>
                  </TableCell>
                  <TableCell>{row.knowledge_count}</TableCell>
                  <TableCell className={row.is_active ? "text-success" : "text-muted-foreground"}>
                    {t(row.is_active ? "Active" : "Inactive")}
                  </TableCell>
                  <TableCell>
                    <div className="flex justify-end">
                      <Button variant="ghost" size="icon-sm" aria-label={t("Edit {{name}}", { name: row.name })}
                        title={t("Edit department")} onClick={() => setAction({ kind: "edit", row })}><Pencil aria-hidden /></Button>
                      <Button variant="ghost" size="icon-sm" aria-label={statusLabel} title={statusLabel}
                        onClick={() => setAction({ kind: "status", row })}><Power aria-hidden /></Button>
                      <span title={row.id === 1 ? t("The default department is protected.")
                        : blocked ? t("Remove all members and knowledge base references before deleting.") : t("Delete department")}>
                        <Button variant="ghost" size="icon-sm" className="text-destructive" disabled={blocked}
                          aria-label={t("Delete {{name}}", { name: row.name })} onClick={() => setAction({ kind: "delete", row })}>
                          <Trash2 aria-hidden />
                        </Button>
                      </span>
                    </div>
                  </TableCell>
                </TableRow>
              )
            })}
          </TableBody>
        </Table>
      )}
      {action && (
        <DepartmentDialog action={action} onClose={() => setAction(undefined)} onSaved={() => {
          if (action.kind === "create") setQuery("")
          setAction(undefined)
          reload()
        }} />
      )}
    </div>
  )
}

function DepartmentDialog({ action, onClose, onSaved }: {
  action: Action
  onClose: () => void
  onSaved: () => void
}) {
  const { t } = useTranslation()
  const [existing, setExisting] = useState(false)
  const [error, setError] = useState("")
  const [saving, setSaving] = useState(false)
  const { kind, row } = action
  const editing = kind === "create" || kind === "edit"
  const danger = kind === "delete" || (kind === "status" && row.is_active)
  const title = {
    create: t("Add department"), edit: t("Edit department"),
    delete: t("Delete {{name}}?", { name: row?.name }),
    status: t(row?.is_active ? "Disable {{name}}?" : "Enable {{name}}?", { name: row?.name }),
  }[kind]
  const message = {
    create: t("The first administrator gains knowledge administrator access while the department is active. Site permissions stay unchanged."),
    edit: t("Changes apply to all members and sharing lists."),
    delete: t("This permanently deletes the empty department."),
    status: row?.is_active
      ? t("Members lose department access and department administrator privileges. Memberships and sharing settings are kept.")
      : t("Members regain access under the saved sharing settings and department roles."),
  }[kind]

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving) return
    const data = new FormData(event.currentTarget)
    const name = String(data.get("name") ?? "").trim()
    const description = String(data.get("description") ?? "").trim()
    const password = String(data.get("password") ?? "")
    if (editing && name.length < 2) return setError(t("Enter at least two characters for the department name."))
    if (kind === "create" && !existing) {
      if (!password.trim() || password.length < 8) return setError(t("Enter a password of at least 8 characters."))
      if (password !== data.get("confirm")) return setError(t("Passwords do not match"))
    }
    setSaving(true)
    setError("")
    try {
      if (kind === "create") {
        await createDepartment({
          name, description, admin_email: String(data.get("email")).trim(),
          ...(!existing && { admin_password: password }),
        })
      } else if (kind === "edit") await updateDepartment(row.id, { name, description })
      else if (kind === "delete") await deleteDepartment(row.id)
      else await setDepartmentActive(row.id, !row.is_active)
      toast.success(t(kind === "delete" ? "Department deleted" : "Department saved"))
      onSaved()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("Failed to save"))
      setSaving(false)
    }
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !saving) onClose() }}>
      <DialogContent showCloseButton={false} forceRenderOverlay overlayClassName="z-[110]"
        className="z-[111] max-h-[85dvh] w-[90vw] overflow-y-auto">
        <DialogTitle className="text-base wrap-anywhere">{title}</DialogTitle>
        <DialogDescription>{message}</DialogDescription>
        <form onSubmit={save} className="grid gap-4" autoComplete="off">
          {editing && (
            <fieldset className="grid min-w-0 gap-3" disabled={saving}>
              <Label className="grid gap-2">{t("Department name")}
                <Input name="name" required defaultValue={row?.name} minLength={2} maxLength={50} autoFocus />
              </Label>
              <Label className="grid gap-2">{t("Description")}
                <Textarea name="description" defaultValue={row?.description} rows={3} maxLength={255} />
              </Label>
              {kind === "create" && <>
                <Label><Checkbox checked={existing} onCheckedChange={value => { setExisting(value); setError("") }} />
                  {t("Use an existing unassigned account")}
                </Label>
                <Label className="grid gap-2">{t("Administrator email")}
                  <Input name="email" type="email" required maxLength={255} autoComplete="off" />
                </Label>
                {!existing && <>
                  <Label className="grid gap-2">{t("Password")}
                    <Input name="password" type="password" required minLength={8} maxLength={128} autoComplete="new-password" />
                  </Label>
                  <Label className="grid gap-2">{t("Confirm password")}
                    <Input name="confirm" type="password" required minLength={8} maxLength={128} autoComplete="new-password" />
                  </Label>
                </>}
              </>}
            </fieldset>
          )}
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={saving} onClick={onClose}>{t("Cancel")}</Button>
            <Button type="submit" variant={danger ? "destructive" : "default"} disabled={saving}>
              {saving ? t("Saving…") : editing ? t("Save") : kind === "delete" ? t("Delete") : t(row.is_active ? "Disable" : "Enable")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
