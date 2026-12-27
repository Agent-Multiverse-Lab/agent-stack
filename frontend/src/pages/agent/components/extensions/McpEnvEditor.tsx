import { useRef, useState } from "react"
import { Eye, EyeOff, Plus, Trash2 } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { useTranslation } from "@/i18n"

export interface McpVariable {
  id: number
  key: string
  header: string
  value: string
}

interface Props {
  rows: McpVariable[]
  saved: Record<string, string>
  onChange: (rows: McpVariable[]) => void
}

export function McpEnvEditor({ rows, saved, onChange }: Props) {
  const { t } = useTranslation()
  const nextId = useRef(rows.length)
  const [visible, setVisible] = useState<number | null>(null)

  function update(id: number, changes: Partial<McpVariable>) {
    onChange(rows.map((row) => row.id === id ? { ...row, ...changes } : row))
  }

  return (
    <section className="grid gap-2" aria-label={t("Private variables")}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-medium">{t("Private variables")}</h3>
        <Button type="button" variant="outline" size="sm" disabled={rows.length >= 16}
          onClick={() => onChange([...rows, { id: nextId.current++, key: "", header: "", value: "" }])}>
          <Plus aria-hidden />{t("Add variable")}
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">{t("Each value is sent only in its mapped request header. Use a unique X- header for each variable.")}</p>
      {rows.map((row) => {
        const isSaved = !!row.key && saved[row.key] === row.header
        const isVisible = visible === row.id
        return (
          <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] gap-2 sm:grid-cols-[1fr_1fr_1.3fr_auto]" key={row.id}>
            <Input aria-label={t("Variable name")} placeholder="TENANT" value={row.key} required maxLength={48}
              pattern="[A-Z][A-Z0-9_]{0,47}" onChange={(event) => update(row.id, { key: event.target.value.toUpperCase() })} />
            <Input aria-label={t("Request header")} placeholder="X-Tenant" value={row.header} required maxLength={63}
              onChange={(event) => update(row.id, { header: event.target.value })} />
            <div className="relative col-span-2 row-start-2 sm:col-span-1 sm:row-start-auto">
              <Input type={isVisible ? "text" : "password"} autoComplete="new-password" className="pr-8"
                placeholder={isSaved ? t("Saved · leave blank to keep") : t("Variable value")}
                aria-label={t("Variable value")} value={row.value} required={!isSaved} maxLength={8192}
                onChange={(event) => update(row.id, { value: event.target.value })} />
              <Button type="button" variant="ghost" size="icon-xs" className="absolute right-1 top-1" disabled={!row.value}
                aria-label={t(isVisible ? "Hide variable" : "Show variable")} onClick={() => setVisible(isVisible ? null : row.id)}>
                {isVisible ? <EyeOff aria-hidden /> : <Eye aria-hidden />}
              </Button>
            </div>
            <Button type="button" variant="ghost" size="icon" aria-label={t("Remove variable")}
              onClick={() => onChange(rows.filter(({ id }) => id !== row.id))}>
              <Trash2 aria-hidden />
            </Button>
          </div>
        )
      })}
    </section>
  )
}
