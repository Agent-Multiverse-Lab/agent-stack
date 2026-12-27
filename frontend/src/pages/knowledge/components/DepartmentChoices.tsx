import { useEffect, useState } from "react"

import { listDepartmentOptions, type DepartmentOption } from "@/api/departments"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Label } from "@/components/ui/label"
import { useTranslation } from "@/i18n"

export function useDepartmentOptions(enabled: boolean) {
  const [options, setOptions] = useState<DepartmentOption[]>()
  const [failed, setFailed] = useState(false)
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    setOptions(undefined)
    setFailed(false)
    listDepartmentOptions(controller.signal).then(items => {
      if (!controller.signal.aborted) setOptions(items)
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [enabled, retry])

  return { options, failed, reload: () => setRetry(value => value + 1) }
}

export function DepartmentChoices({ directory, label, members, onChange }: {
  directory: ReturnType<typeof useDepartmentOptions>
  label: string
  members: string
  onChange: (members: string) => void
}) {
  const { t } = useTranslation()
  const { options, failed, reload } = directory
  if (failed) return (
    <div role="alert" className="text-sm text-destructive">
      {t("Unable to load departments.")}
      <Button type="button" size="sm" variant="ghost" onClick={reload}>{t("Retry")}</Button>
    </div>
  )
  if (!options) return <p role="status">{t("Loading…")}</p>
  const ids = new Set(members.split(/[,，\s]+/).filter(Boolean).map(Number))
  const unavailable = [...ids].filter(id => !options.some(item => item.id === id))

  function toggle(id: number, checked: boolean) {
    if (checked) ids.add(id)
    else ids.delete(id)
    onChange([...ids].join(", "))
  }

  return (
    <div role="group" aria-label={label} className="grid max-h-40 gap-2 overflow-y-auto rounded-lg border p-2">
      {!options.length && <span className="text-xs text-muted-foreground">{t("No active departments")}</span>}
      {unavailable.map(id => (
        <div key={id} className="flex flex-wrap items-center justify-between gap-1 text-xs text-destructive">
          {t("Unavailable department #{{id}}", { id })}
          <Button type="button" size="sm" variant="outline" onClick={() => toggle(id, false)}>{t("Remove")}</Button>
        </div>
      ))}
      {options.map(({ id, name }) => (
        <Label key={id} className="flex items-center gap-2 text-sm font-normal wrap-anywhere">
          <Checkbox checked={ids.has(id)} onCheckedChange={checked => toggle(id, checked)} />{name}
        </Label>
      ))}
    </div>
  )
}
