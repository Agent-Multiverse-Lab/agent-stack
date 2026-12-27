import { useState } from "react"
import { Popover } from "@base-ui/react/popover"
import { Check, ChevronDown, X } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { useTranslation } from "@/i18n"
import type { graphOptions, GraphScope } from "./graphView"
import { allGraph } from "./graphView"

interface Choice {
  value: string
  label: string
  count?: number
  color?: string
}

function FilterMenu({ label, choices, value, all, setValue }: {
  label: string
  choices: Choice[]
  value: string | null
  all: string
  setValue: (value: string | null) => void
}) {
  const { t } = useTranslation()
  const [query, setQuery] = useState("")
  const term = query.trim().toLocaleLowerCase()
  const items = choices.filter(item => item.label.toLocaleLowerCase().includes(term))
  const active = choices.find(item => item.value === value)
  return (
    <Popover.Root onOpenChange={open => { if (!open) setQuery("") }}>
      <Popover.Trigger aria-label={label} title={active?.label ?? label} disabled={!choices.length}
        render={<Button size="sm" variant={active ? "secondary" : "ghost"} className="max-w-44" />}>
        <span className="truncate">{active?.label ?? label}</span><ChevronDown />
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner align="start" sideOffset={6} className="z-50">
          <Popover.Popup aria-label={label} className="w-64 max-w-[85vw] rounded-lg border bg-popover p-1.5 text-popover-foreground shadow-md outline-none">
            {choices.length > 6 && <Input className="mb-1 h-8 text-xs" placeholder={t("Search")} aria-label={t("Search")}
              value={query} onChange={event => setQuery(event.target.value)} />}
            <div className="grid max-h-64 gap-0.5 overflow-y-auto">
              <Popover.Close onClick={() => setValue(null)} aria-pressed={value === null}
                render={<Button size="sm" variant="ghost" className="justify-start" />}>
                {all}{value === null && <Check className="ml-auto" />}
              </Popover.Close>
              {items.map(item => (
                <Popover.Close key={item.value} title={item.label} aria-pressed={value === item.value}
                  onClick={() => setValue(item.value)}
                  render={<Button size="sm" variant="ghost" className="min-w-0 justify-start" />}>
                  {item.color && <span className="size-2 shrink-0 rounded-full" style={{ backgroundColor: item.color }} />}
                  <span className="truncate">{item.label}</span>
                  <span className="ml-auto text-muted-foreground tabular-nums">{item.count}</span>
                  {item.value === value && <Check />}
                </Popover.Close>
              ))}
            </div>
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  )
}

export function GraphFilters({ options, files, scope, onChange }: {
  options: ReturnType<typeof graphOptions>
  files: Map<string, string>
  scope: GraphScope
  onChange: (scope: GraphScope) => void
}) {
  const { t } = useTranslation()
  const filenames = options.files.map(id => files.get(id) ?? id)
  const duplicate = new Set<string>()
  const seen = new Set<string>()
  for (const name of filenames) {
    if (seen.has(name)) duplicate.add(name)
    seen.add(name)
  }
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-1">
      <FilterMenu label={t("Filter by document")} all={t("All documents")} value={scope.fileId}
        choices={options.files.map(value => {
          const name = files.get(value) ?? value
          return { value, label: duplicate.has(name) ? `${name} · ${value.slice(-8)}` : name }
        })}
        setValue={fileId => onChange({ ...scope, fileId })} />
      <FilterMenu label={t("Entity types")} all={t("All Types")} value={scope.entityType}
        choices={options.entityTypes.map(({ name, count }) => ({
          value: name, label: name || t("Type unspecified"), count, color: options.colors.get(name)
        }))}
        setValue={entityType => onChange({ ...scope, entityType })} />
      <FilterMenu label={t("Relation types")} all={t("All Types")} value={scope.relationType}
        choices={options.relationTypes.map(({ name, count }) => ({ value: name, label: name || t("Type unspecified"), count }))}
        setValue={relationType => onChange({ ...scope, relationType })} />
      {Object.values(scope).some(value => value !== null) && (
        <Button size="icon-xs" variant="ghost" aria-label={t("Clear filters")} title={t("Clear filters")}
          onClick={() => onChange(allGraph)}><X /></Button>
      )}
    </div>
  )
}
