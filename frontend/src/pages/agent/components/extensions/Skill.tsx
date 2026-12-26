import { useEffect, useRef, useState } from "react"
import { BlocksIcon, ChevronRightIcon, SearchIcon, UploadIcon } from "lucide-react"

import { listAgents } from "@/api/agent"
import { getSkill, listSkills, prepareSkill, type SkillDetail, type SkillDraft, type SkillSummary } from "@/api/skill"
import type { Agent } from "@/types/agent"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group"
import { useTranslation } from "@/i18n"
import { SettingsExtensions } from "../SettingsExtensions"
import { SkillEditor } from "./SkillEditor"

export function Skill({ isAdmin = false }: { isAdmin?: boolean }) {
  const { t } = useTranslation()
  const input = useRef<HTMLInputElement>(null)
  const [skills, setSkills] = useState<SkillSummary[]>([])
  const [agents, setAgents] = useState<Agent[]>([])
  const [selection, setSelection] = useState<SkillDraft | SkillDetail | null>(null)
  const [search, setSearch] = useState("")
  const [isPreview, setIsPreview] = useState(false)
  const [isLoading, setIsLoading] = useState(true)
  const [isOpening, setIsOpening] = useState(false)
  const [error, setError] = useState("")
  const [generation, setGeneration] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setIsLoading(true)
    setError("")
    Promise.all([listSkills(signal), listAgents(signal)]).then(([items, roles]) => {
      if (signal.aborted) return
      setSkills(items)
      setAgents(roles)
    }).catch((cause) => {
      if (!signal.aborted) setError(cause instanceof Error ? cause.message : t("Request failed"))
    }).finally(() => {
      if (!signal.aborted) setIsLoading(false)
    })
    return () => controller.abort()
  }, [generation, t])

  async function open(request: Promise<SkillDraft | SkillDetail>) {
    setError("")
    setIsOpening(true)
    try {
      setSelection(await request)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Request failed"))
    } finally {
      setIsOpening(false)
    }
  }

  if (isPreview) return <SettingsExtensions kind="skills" onExit={() => setIsPreview(false)} />

  const query = search.trim().toLowerCase()
  const results = skills.filter((skill) => [skill.name, skill.description, ...skill.agent_slugs]
    .some((text) => text.toLowerCase().includes(query)))

  return (
    <div className="flex min-w-0 flex-col gap-4" aria-busy={isOpening || isLoading}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <InputGroup className="min-w-0 max-w-[280px] flex-1">
          <InputGroupAddon><SearchIcon aria-hidden="true" /></InputGroupAddon>
          <InputGroupInput aria-label={t("Search skills")} placeholder={t("Search skills")}
            value={search} onChange={(event) => setSearch(event.target.value)} />
        </InputGroup>
        <Input ref={input} className="hidden" type="file" hidden accept=".md,.zip" aria-label={t("Skill package")}
          onChange={(event) => {
            const file = event.target.files?.[0]
            event.target.value = ""
            if (file) void open(prepareSkill(file))
          }} />
        <Button disabled={isOpening || isLoading} onClick={() => input.current?.click()}>
          <UploadIcon aria-hidden="true" />{t("Import skill")}
        </Button>
      </div>
      {error && <div role="alert" className="flex items-center justify-between gap-2 text-sm text-destructive">
        {error}<Button size="sm" variant="outline" onClick={() => setGeneration((v) => v + 1)}>{t("Retry")}</Button>
      </div>}
      {isLoading || isOpening ? <p role="status" className="text-sm text-muted-foreground">{t("Loading…")}</p>
        : results.length ? (
          <ul aria-label={t("Installed skills")} className="m-0 list-none divide-y p-0">
            {results.map((item) => (
              <li key={item.slug}>
                <Button variant="ghost" aria-label={item.name} aria-haspopup="dialog"
                  className="grid h-auto w-full grid-cols-[minmax(0,1fr)_auto_auto_auto] gap-3 px-2 py-3 text-left"
                  onClick={() => void open(getSkill(item.slug))}>
                  <span className="flex min-w-0 flex-col gap-1">
                    <span className="truncate font-medium">{item.name}</span>
                    <span className="truncate text-xs font-normal text-muted-foreground">{item.description}</span>
                    <span className="truncate text-xs font-normal text-muted-foreground">
                      {item.agent_slugs.map((slug) => agents.find((agent) => agent.id === slug)?.name ?? slug).join(" · ") || t("No agents assigned")}
                    </span>
                  </span>
                  <Badge variant="outline">{t(item.visibility === "shared" ? "Shared skill" : "Personal skill")}</Badge>
                  <Badge variant="secondary">{t(item.enabled ? "Enabled" : "Disabled")}</Badge>
                  <ChevronRightIcon aria-hidden="true" className="text-muted-foreground" />
                </Button>
              </li>
            ))}
          </ul>
        ) : !error && (
          <Empty className="min-h-60 border-0">
            <EmptyHeader>
              <EmptyMedia variant="icon"><BlocksIcon aria-hidden="true" /></EmptyMedia>
              <EmptyTitle>{t(query ? "No matching skills" : "No installed skills")}</EmptyTitle>
              {!query && <EmptyDescription>{t("Import SKILL.md or a ZIP package, then choose which agents can use it.")}</EmptyDescription>}
            </EmptyHeader>
            {query ? <Button variant="outline" onClick={() => setSearch("")}>{t("Clear filters")}</Button>
              : <Button variant="outline" onClick={() => setIsPreview(true)}>{t("Explore local preview")}</Button>}
          </Empty>
        )}
      {selection && <SkillEditor key={"id" in selection ? selection.id : selection.revision}
        item={selection} agents={agents} isAdmin={isAdmin} onReload={setSelection}
        onClose={() => setSelection(null)} onSaved={() => {
          setSelection(null)
          setSearch("")
          setGeneration((v) => v + 1)
        }} />}
    </div>
  )
}
