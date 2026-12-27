import { useState } from "react"
import { BoxesIcon, ChevronRightIcon } from "lucide-react"

import type { SkillSummary } from "@/api/skill"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Label } from "@/components/ui/label"
import { useTranslation } from "@/i18n"
import { skillSuites, type SkillSuite } from "./skill-catalog"

interface Props {
  query: string
  installed: SkillSummary[]
  disabled: boolean
  onPrepare: (files: File[]) => void
}

export function SkillCatalog({ query, installed, disabled, onPrepare }: Props) {
  const { t } = useTranslation()
  const [suite, setSuite] = useState<SkillSuite | null>(null)
  const [selected, setSelected] = useState<string[]>([])
  const existing = new Set(installed.map((item) => item.slug))
  const ready = suite?.entries.filter(({ slug }) => selected.includes(slug) && !existing.has(slug)) ?? []
  const visible = skillSuites.filter((group) => {
    if (!query) return true
    const terms = [group.title, group.description, ...group.entries.flatMap(({ title, slug, description }) => [title, slug, description])]
    return terms.some((term) => term.toLowerCase().includes(query) || t(term).toLowerCase().includes(query))
  })

  if (!visible.length) return null

  return (
    <section className="space-y-2" aria-label={t("Recommended skill suites")}>
      <h3 className="text-sm font-medium">{t("Recommended skill suites")}</h3>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,260px),1fr))] gap-3">
        {visible.map((group) => {
          const available = group.entries.filter(({ slug }) => !existing.has(slug))
          return (
            <Button key={group.title} variant="outline" aria-label={t(group.title)} aria-haspopup="dialog"
              disabled={disabled} className="flex h-auto min-w-0 flex-col items-stretch justify-start gap-2 rounded-xl p-4 text-left"
              onClick={() => {
                setSelected(available.map(({ slug }) => slug))
                setSuite(group)
              }}>
              <span className="flex min-w-0 items-center gap-2">
                <BoxesIcon aria-hidden="true" className="text-muted-foreground" />
                <span className="truncate font-medium">{t(group.title)}</span>
                <ChevronRightIcon aria-hidden="true" className="ml-auto text-muted-foreground" />
              </span>
              <span className="text-xs leading-relaxed whitespace-normal text-muted-foreground">{t(group.description)}</span>
              <span className="mt-auto flex items-center justify-between gap-2 text-xs text-muted-foreground">
                {t("Bundled with AM")}
                <Badge variant={available.length ? "secondary" : "success"}>
                  {t("Installed {{count}} of {{total}}", { count: group.entries.length - available.length, total: group.entries.length })}
                </Badge>
              </span>
            </Button>
          )
        })}
      </div>
      {suite && (
        <Dialog open onOpenChange={(open) => { if (!open) setSuite(null) }}>
          <DialogContent className="z-[111] flex max-h-[86dvh] w-[660px] max-w-[94vw] flex-col"
            overlayClassName="z-[110]" forceRenderOverlay>
            <DialogHeader className="pr-7">
              <DialogTitle>{t(suite.title)}</DialogTitle>
              <DialogDescription>{t("Choose bundled Markdown files. Review agent access and confirm installation in the next step.")}</DialogDescription>
            </DialogHeader>
            <div className="min-h-0 space-y-3 overflow-y-auto p-1">
              {suite.entries.map(({ title, slug, content, description }) => (
                <Collapsible key={slug} className="space-y-2 rounded-lg border p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <Label className="min-w-0 flex-1">
                      <Checkbox checked={selected.includes(slug) && !existing.has(slug)}
                        disabled={disabled || existing.has(slug)}
                        onCheckedChange={(checked) => setSelected((old) => checked ? [...old, slug] : old.filter((id) => id !== slug))} />
                      <span className="truncate">{t(title)}</span>
                    </Label>
                    {existing.has(slug) && <Badge variant="secondary">{t("Installed")}</Badge>}
                    <CollapsibleTrigger render={<Button variant="outline" size="sm" />}
                      aria-label={t("Preview {{name}}", { name: t(title) })}>SKILL.md</CollapsibleTrigger>
                  </div>
                  <p className="break-all font-mono text-xs text-muted-foreground">{slug}</p>
                  <p className="text-sm text-muted-foreground">{t(description)}</p>
                  <CollapsibleContent>
                    <pre className="max-h-56 overflow-auto rounded-md bg-muted p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words">{content}</pre>
                  </CollapsibleContent>
                </Collapsible>
              ))}
            </div>
            <DialogFooter className="flex-wrap">
              <Button variant="outline" onClick={() => setSuite(null)}>{t("Close")}</Button>
              <Button disabled={disabled || !ready.length} onClick={() => {
                setSuite(null)
                onPrepare(ready.map(({ slug, content }) => new File([content], `${slug}.md`, { type: "text/markdown" })))
              }}>{t("Review installation ({{count}})", { count: ready.length })}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </section>
  )
}
