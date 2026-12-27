import { useEffect, useRef, useState } from "react"
import { toast } from "sonner"

import { saveCatalogBase } from "@/api/knowledge-catalog"
import type { CatalogBase, CatalogInput, CatalogTypes, ShareScope } from "@/api/knowledge-catalog"
import { listModels } from "@/api/model"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"

type ScopeDraft = { level: ShareScope["access_level"] | "private"; members: string }

function scopeDraft(scope?: ShareScope | null): ScopeDraft {
  const ids = scope?.access_level === "user" ? scope.user_uids : scope?.department_ids
  return { level: scope?.access_level ?? "private", members: ids?.join(", ") ?? "" }
}

function parseScope({ level, members }: ScopeDraft): ShareScope | null {
  if (level === "private") return null
  if (level === "global") return { access_level: level }
  const ids = [...new Set(members.split(/[,，\s]+/).filter(Boolean))]
  if (!ids.length) return null
  if (level === "user") return { access_level: level, user_uids: ids }
  if (ids.some(id => !/^\d+$/.test(id) || !Number.isSafeInteger(Number(id)))) return null
  return { access_level: level, department_ids: ids.map(Number) }
}

function ScopeField({ value, onChange, readLevel }: {
  value: ScopeDraft
  onChange: (next: ScopeDraft) => void
  readLevel?: ScopeDraft["level"]
}) {
  const { t } = useTranslation()
  const id = readLevel ? "catalog-manage" : "catalog-read"
  const labels = {
    private: readLevel ? t("No additional managers") : t("Private"),
    global: readLevel ? t("All knowledge administrators") : t("Everyone"),
    user: t("Specific users"),
    department: t("Specific departments"),
  }
  const levels: ScopeDraft["level"][] = readLevel && readLevel !== "global"
    ? ["private", readLevel] : ["private", "global", "user", "department"]
  const placeholder = value.level === "user" ? t("User IDs, comma-separated") : t("Department IDs, comma-separated")
  return (
    <div className="grid min-w-0 gap-2">
      <Label htmlFor={id}>{readLevel ? t("Management access") : t("Read access")}</Label>
      <Select value={value.level} onValueChange={level => { if (level) onChange({ level, members: "" }) }}>
        <SelectTrigger id={id} className="w-full"><SelectValue>{labels[value.level]}</SelectValue></SelectTrigger>
        <SelectContent>{levels.map(level => <SelectItem key={level} value={level}>{labels[level]}</SelectItem>)}</SelectContent>
      </Select>
      {(value.level === "user" || value.level === "department") && (
        <Input aria-label={readLevel ? t("Manager IDs") : t("Reader IDs")} placeholder={placeholder} required
          value={value.members} onChange={event => onChange({ ...value, members: event.target.value })} />
      )}
    </div>
  )
}

export function ManagedBaseDialog({ base, types, onClose, onSaved }: {
  base?: CatalogBase
  types: CatalogTypes
  onClose: () => void
  onSaved: () => void
}) {
  const { t } = useTranslation()
  const [name, setName] = useState(base?.name ?? "")
  const [description, setDescription] = useState(base?.description ?? "")
  const [kind, setKind] = useState(base?.kb_type ?? (types.milvus ? "milvus" : Object.keys(types)[0] ?? ""))
  const [params, setParams] = useState<Record<string, string>>({})
  const [read, setRead] = useState(() => scopeDraft(base?.share_config?.read_scope))
  const [manage, setManage] = useState(() => scopeDraft(base?.share_config?.manage_scope))
  const [models, setModels] = useState<string[]>([])
  const [model, setModel] = useState("")
  const [modelError, setModelError] = useState("")
  const [retry, setRetry] = useState(0)
  const [error, setError] = useState("")
  const [saving, setSaving] = useState(false)
  const pending = useRef(false)
  const needsModel = !base && kind === "milvus"
  const fields = types[kind]?.create_params?.options ?? []
  const replaceConnection = !base || Object.values(params).some(value => value.trim())
  const missingParams = replaceConnection && fields.some(field => field.required && !params[field.key]?.trim())
  const canSave = name.trim() && kind && !missingParams && (!needsModel || model) && !saving

  useEffect(() => {
    if (!needsModel) return
    let active = true
    setModelError("")
    setModels([])
    setModel("")
    listModels("embedding").then(providers => {
      if (!active) return
      const specs = Object.values(providers).flatMap(provider =>
        provider.models.map(item => provider.provider_id + ":" + item.model_id))
      setModels(specs)
      if (specs.length === 1) setModel(specs[0])
      if (!specs.length) setModelError(t("Please enable an embedding model in model settings first."))
    }).catch((caught: unknown) => {
      if (active) setModelError(caught instanceof Error ? caught.message : t("Request failed"))
    })
    return () => { active = false }
  }, [needsModel, retry, t])

  async function handleSave(event: React.FormEvent) {
    event.preventDefault()
    if (!canSave || pending.current) return
    const payload: CatalogInput = { name: name.trim(), description: description.trim() }
    if (!base) payload.kb_type = kind
    if (needsModel) payload.embedding_model_spec = model
    if (fields.length && replaceConnection) {
      payload.additional_params = Object.fromEntries(fields.map(({ key }) => [key, params[key]?.trim() ?? ""]))
    }
    const initialRead = scopeDraft(base?.share_config?.read_scope)
    const initialManage = scopeDraft(base?.share_config?.manage_scope)
    if (read.level !== initialRead.level || read.members !== initialRead.members ||
        manage.level !== initialManage.level || manage.members !== initialManage.members) {
      const readers = parseScope(read)
      const managers = parseScope(manage)
      if ((!readers && read.level !== "private") || (!managers && manage.level !== "private")) {
        setError(t("Enter user IDs or numeric department IDs."))
        return
      }
      if (managers && readers?.access_level !== "global" && (
        managers.access_level !== readers?.access_level ||
        managers.user_uids?.some(id => !readers?.user_uids?.includes(id)) ||
        managers.department_ids?.some(id => !readers?.department_ids?.includes(id))
      )) {
        setError(t("Managers must also have read access."))
        return
      }
      payload.share_config = readers ? { version: 2, read_scope: readers, manage_scope: managers } : null
    }
    pending.current = true
    setSaving(true)
    setError("")
    try {
      await saveCatalogBase(payload, base?.kb_id)
      toast.success(t("Knowledge base settings saved"))
      onSaved()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("Failed to save"))
    } finally {
      pending.current = false
      setSaving(false)
    }
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !pending.current) onClose() }}>
      <DialogContent className="max-h-[85vh] overflow-auto" showCloseButton={!saving}>
        <DialogHeader>
          <DialogTitle>{base ? t("Edit knowledge base") : t("Create managed knowledge base")}</DialogTitle>
          <DialogDescription>{t("Only knowledge administrators can manage shared collections.")}</DialogDescription>
        </DialogHeader>
        <form className="grid gap-4" onSubmit={handleSave}>
          <fieldset className="grid min-w-0 gap-4" disabled={saving}>
            <Label className="grid gap-2">{t("Knowledge base name")}
              <Input value={name} maxLength={255} onChange={event => setName(event.target.value)} autoFocus required />
            </Label>
            <Label className="grid gap-2">{t("Description (optional)")}
              <Textarea value={description} rows={2} maxLength={10000} onChange={event => setDescription(event.target.value)} />
            </Label>
            {!base && <div className="grid gap-2">
              <Label htmlFor="catalog-kind">{t("Knowledge source")}</Label>
              <Select value={kind} onValueChange={value => {
                if (!value || kind === value) return
                setKind(value)
                setParams({})
                setError("")
              }}>
                <SelectTrigger id="catalog-kind" className="w-full"><SelectValue>{types[kind]?.name || kind}</SelectValue></SelectTrigger>
                <SelectContent>{Object.entries(types).map(([type, entry]) =>
                  <SelectItem key={type} value={type}>{entry.name || type}</SelectItem>)}</SelectContent>
              </Select>
            </div>}
            {needsModel && <div className="grid gap-2">
              <Label htmlFor="catalog-model">{t("Embedding model")}</Label>
              <Select value={model || null} onValueChange={value => setModel(value ?? "")} disabled={!models.length}>
                <SelectTrigger id="catalog-model" className="w-full"><SelectValue placeholder={t("Select an enabled model")} /></SelectTrigger>
                <SelectContent>{models.map(spec => <SelectItem key={spec} value={spec}>{spec}</SelectItem>)}</SelectContent>
              </Select>
              {modelError && <p role="alert" className="text-xs text-destructive">{modelError}
                <Button type="button" size="sm" variant="ghost" onClick={() => setRetry(value => value + 1)}>{t("Retry")}</Button>
              </p>}
            </div>}
            {base && fields.length > 0 && <p className="text-xs text-muted-foreground">{t("Leave all connection fields blank to keep the current credentials.")}</p>}
            {fields.map(field => (
              <div key={field.key} className="grid gap-2">
                <Label htmlFor={field.key}>{field.label}</Label>
                <Input id={field.key} type={field.type === "password" ? "password" : "text"}
                  autoComplete={field.type === "password" ? "new-password" : "off"}
                  required={replaceConnection && field.required} value={params[field.key] ?? ""}
                  onChange={event => setParams({ ...params, [field.key]: event.target.value })} />
                {field.description && <p className="text-xs leading-5 text-muted-foreground">{field.description}</p>}
              </div>
            ))}
            <div className="grid items-start gap-3 sm:grid-cols-2">
              <ScopeField value={read} onChange={value => {
                if (read.level !== value.level && value.level !== "global" && value.level !== manage.level) setManage(scopeDraft())
                setRead(value)
              }} />
              {read.level !== "private" && <ScopeField value={manage} readLevel={read.level} onChange={setManage} />}
            </div>
          </fieldset>
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="ghost" disabled={saving} onClick={onClose}>{t("Cancel")}</Button>
            <Button type="submit" disabled={!canSave}>{saving && <Spinner />}{t("Save")}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
