import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react"
import { Popover } from "@base-ui/react/popover"
import { BookOpen, ChevronDown, Search } from "lucide-react"

import { listKnowledgeBases, type KnowledgeBase } from "@/api/knowledge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useTranslation } from "@/i18n"

interface NewChatKnowledgeProps {
  disabled: boolean
  selected: string[]
  setSelected: Dispatch<SetStateAction<string[]>>
}

export function NewChatKnowledge({ disabled, selected, setSelected }: NewChatKnowledgeProps) {
  const { t } = useTranslation()
  const search = useRef<HTMLInputElement>(null)
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState("")
  const [bases, setBases] = useState<KnowledgeBase[]>([])
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)
  const [reload, setReload] = useState(0)

  useEffect(() => {
    if (!open) return
    let active = true
    setLoading(true)
    setFailed(false)
    listKnowledgeBases()
      .then(items => {
        if (!active) return
        const available = items.filter(item => item.status === "active")
        setBases(available)
        const ids = new Set(available.map(item => item.kb_id))
        setSelected(current => current.every(id => ids.has(id)) ? current : current.filter(id => ids.has(id)))
      })
      .catch(() => { if (active) setFailed(true) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [open, reload, setSelected])

  const term = query.trim().toLocaleLowerCase()
  const matches = bases.filter(base =>
    [base.name, base.description, base.kb_id].some(value => value.toLocaleLowerCase().includes(term))
  )
  const names = bases.filter(base => selected.includes(base.kb_id)).map(base => base.name)
  const label = names.length ? names.join(", ") : t("Select knowledge bases")

  return (
    <Popover.Root open={open} onOpenChange={visible => { setOpen(visible); if (!visible) setQuery("") }}>
      <Popover.Trigger disabled={disabled} title={label} render={
        <Button variant="ghost" size="sm"
          className="h-7 min-w-0 max-w-1/2 shrink gap-1.5 rounded-md text-[13px] text-muted-foreground" />
      }>
        <BookOpen />
        <span className="truncate">{label}</span>
        {selected.length > 1 && <span className="rounded bg-selection px-1 text-[11px] text-selection-foreground tabular-nums">{selected.length}</span>}
        <ChevronDown />
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner side="top" align="start" sideOffset={4} className="z-50">
          <Popover.Popup initialFocus={search} aria-label={t("Select knowledge bases")}
            className="flex max-h-(--available-height) w-[min(320px,85vw)] flex-col overflow-hidden rounded-lg border bg-popover text-popover-foreground shadow-md outline-none">
            <div className="mx-3 mt-1.5 flex shrink-0 items-center gap-1.5">
              <Search className="size-3.5 shrink-0 text-muted-foreground" />
              <Input ref={search} type="search" aria-label={t("Search knowledge bases")} placeholder={t("Search knowledge bases")}
                value={query} onChange={event => setQuery(event.target.value)}
                className="h-7 border-0 bg-transparent p-0 text-[13px] focus-visible:ring-0" />
            </div>
            <div className="max-h-[260px] min-h-0 overflow-y-auto px-1.5 py-1">
              {loading ? (
                <p role="status" className="py-5 text-center text-xs text-muted-foreground">{t("Loading…")}</p>
              ) : failed ? (
                <div role="alert" className="flex items-center justify-between gap-2 p-2 text-xs">
                  {t("Unable to load knowledge bases")}
                  <Button variant="outline" size="sm" onClick={() => setReload(value => value + 1)}>{t("Retry")}</Button>
                </div>
              ) : !matches.length ? (
                <p role="status" className="py-5 text-center text-xs text-muted-foreground">
                  {term ? t("No matching knowledge bases") : t("No active knowledge bases")}
                </p>
              ) : matches.map(base => (
                <Label key={base.kb_id} title={base.kb_id}
                  className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] font-normal hover:bg-accent">
                  <Checkbox checked={selected.includes(base.kb_id)} disabled={disabled}
                    onCheckedChange={checked => setSelected(current => checked
                      ? [...current, base.kb_id] : current.filter(id => id !== base.kb_id))} />
                  <span className="min-w-0">
                    <span className="block truncate">{base.name}</span>
                    <span className="block truncate text-xs text-muted-foreground">{base.description || base.kb_id}</span>
                  </span>
                </Label>
              ))}
            </div>
            <div className="flex shrink-0 items-center justify-between gap-2 border-t p-2">
              <p className="pl-1 text-xs leading-4 text-muted-foreground">{t("Agents in this chat can search the selected knowledge bases.")}</p>
              <Button type="button" variant="ghost" size="sm" disabled={disabled || !selected.length} onClick={() => setSelected([])}>
                {t("Clear selection")}
              </Button>
            </div>
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  )
}
