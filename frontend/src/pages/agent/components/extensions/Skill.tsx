import { useEffect, useRef, useState } from "react"
import { BlocksIcon, RefreshCwIcon, SearchIcon, UploadIcon } from "lucide-react"

import { listAgents } from "@/api/agent"
import { getSkill, listSkills, prepareSkill, updateSkill, type SkillDetail, type SkillSummary } from "@/api/skill"
import type { Agent } from "@/types/agent"
import { Badge } from "@/components/ui/badge"
import { Switch } from "@/components/ui/switch"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group"
import { useTranslation } from "@/i18n"
import { SettingsExtensions } from "../SettingsExtensions"
import { SkillBatch } from "./SkillBatch"
import { SkillEditor } from "./SkillEditor"
import type { SkillUpload } from "./SkillInstallPreview"

function validPackage(file: File) {
  return /\.(md|zip)$/i.test(file.name) && file.size > 0 && file.size <= 8 * 1024 * 1024
}

function canManage(skill: SkillSummary) {
  return skill.can_manage && skill.source_type !== "builtin"
}

export function Skill({ isAdmin = false, initialSearch = "" }: { isAdmin?: boolean; initialSearch?: string }) {
  const { t } = useTranslation()
  const input = useRef<HTMLInputElement>(null)
  const [skills, setSkills] = useState<SkillSummary[]>([])
  const [agents, setAgents] = useState<Agent[]>([])
  const [selection, setSelection] = useState<SkillUpload[] | SkillDetail | null>(null)
  const [search, setSearch] = useState(initialSearch)
  const [isToggling, setIsToggling] = useState(false)
  const [isBatchOpen, setIsBatchOpen] = useState(false)
  const [isPreview, setIsPreview] = useState(false)
  const [isLoading, setIsLoading] = useState(true)
  const [isOpening, setIsOpening] = useState(false)
  const [error, setError] = useState<{ message: string; retry?: () => void } | null>(null)
  const [generation, setGeneration] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setIsLoading(true)
    setError(null)
    Promise.all([listSkills(signal), listAgents(signal)]).then(([items, roles]) => {
      if (signal.aborted) return
      setSkills(items)
      setAgents(roles)
    }).catch((cause) => {
      if (!signal.aborted) setError({ message: cause instanceof Error ? cause.message : t("Request failed") })
    }).finally(() => {
      if (!signal.aborted) setIsLoading(false)
    })
    return () => controller.abort()
  }, [generation, t])

  async function prepare(file: File): Promise<SkillUpload> {
    if (!validPackage(file)) {
      return { file, error: t("Choose a non-empty Markdown or ZIP file up to 8 MiB.") }
    }
    try {
      return { file, draft: await prepareSkill(file) }
    } catch (cause) {
      return { file, error: cause instanceof Error ? cause.message : t("Request failed") }
    }
  }

  async function open(source: File[] | string) {
    if (Array.isArray(source) && source.length === 1 && !validPackage(source[0])) {
      setError({
        message: t("Choose a non-empty Markdown or ZIP file up to 8 MiB."),
        retry: () => input.current?.click(),
      })
      return
    }
    setError(null)
    setIsOpening(true)
    try {
      if (typeof source === "string") {
        setSelection(await getSkill(source))
      } else {
        const uploads: SkillUpload[] = []
        for (const file of source) {
          if (!input.current) return
          uploads.push(await prepare(file))
        }
        if (uploads.length === 1 && uploads[0].error) {
          setError({ message: uploads[0].error, retry: () => void open(source) })
        } else setSelection(uploads)
      }
    } catch (cause) {
      setError({
        message: cause instanceof Error ? cause.message : t("Request failed"),
        retry: () => void open(source),
      })
    } finally {
      setIsOpening(false)
    }
  }

  async function toggle(skill: SkillSummary) {
    setError(null)
    setIsToggling(true)
    try {
      const updated = await updateSkill(skill, { enabled: !skill.enabled })
      setSkills((old) => old.map((item) => item.slug === skill.slug ? updated : item))
    } catch (cause) {
      setError({ message: cause instanceof Error ? cause.message : t("Request failed") })
    } finally {
      setIsToggling(false)
    }
  }

  if (isPreview) return <SettingsExtensions kind="skills" onExit={() => setIsPreview(false)} />

  const query = search.trim().toLowerCase()
  const names = new Map(agents.map((agent) => [agent.id, agent.name]))
  const assignedNames = (skill: SkillSummary) => skill.agent_slugs.map((id) => names.get(id) ?? id)
  const results = skills.filter((skill) => {
    if (initialSearch && search === initialSearch) return skill.agent_slugs.includes(initialSearch)
    return [skill.name, skill.slug, skill.description, ...skill.agent_slugs, ...assignedNames(skill)]
      .some((text) => text.toLowerCase().includes(query))
  })

  const manageable = results.filter(canManage)

  return (
    <div className="flex min-w-0 flex-col gap-4" aria-busy={isOpening || isLoading || isToggling}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <InputGroup className="min-w-0 max-w-[280px] flex-1">
          <InputGroupAddon><SearchIcon aria-hidden="true" /></InputGroupAddon>
          <InputGroupInput aria-label={t("Search skills")} placeholder={t("Search skills")}
            value={search} onChange={(event) => setSearch(event.target.value)} />
        </InputGroup>
        <Input ref={input} className="hidden" type="file" hidden multiple accept=".md,.zip" aria-label={t("Skill package")}
          onChange={(event) => {
            const files = Array.from(event.target.files ?? [])
            event.target.value = ""
            if (files.length) void open(files)
          }} />
        <div className="flex items-center gap-2">
          <Button disabled={isOpening || isLoading || isToggling} variant="outline" size="icon"
            aria-label={t("Refresh skills")} onClick={() => setGeneration((v) => v + 1)}>
            <RefreshCwIcon aria-hidden="true" />
          </Button>
          <Button variant="outline" aria-haspopup="dialog" disabled={isOpening || isLoading || isToggling || !manageable.length}
            onClick={() => { setError(null); setIsBatchOpen(true) }}>
            {t("Manage skills in bulk")}
          </Button>
          <Button disabled={isOpening || isLoading || isToggling} onClick={() => input.current?.click()}>
            <UploadIcon aria-hidden="true" />{t("Import skill")}
          </Button>
        </div>
      </div>
      {error && <div role="alert" className="flex items-center justify-between gap-2 text-sm text-destructive">
        {error.message}
        <Button size="sm" variant="outline" onClick={error.retry ?? (() => setGeneration((v) => v + 1))}>{t("Retry")}</Button>
      </div>}
      {isLoading || isOpening ? <p role="status" className="text-sm text-muted-foreground">{t("Loading…")}</p>
        : results.length ? (
          <ul aria-label={t("Installed skills")} className="space-y-5">
            {(["private", "shared"] as const).map((visibility) => {
              const group = results.filter((skill) => skill.visibility === visibility)
              if (!group.length) return null
              return (
                <li key={visibility} className="space-y-2">
                  <h3 className="flex items-center gap-2 text-sm font-medium">
                    {t(visibility === "private" ? "Personal skills" : "Shared skills")}
                    <Badge variant="secondary">{group.length}</Badge>
                  </h3>
                  <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,280px),1fr))] gap-3">
                    {group.map((item) => (
                      <li key={item.slug} className="relative flex min-w-0 rounded-xl border bg-card text-card-foreground">
                        <Button variant="ghost" aria-label={item.name} aria-haspopup="dialog" disabled={isToggling}
                          className="flex h-auto w-full flex-col items-stretch justify-start gap-2 rounded-xl p-4 text-left"
                          onClick={() => void open(item.slug)}>
                          <span className="flex min-w-0 items-center gap-2 pr-14">
                            <BlocksIcon aria-hidden="true" className="text-muted-foreground" />
                            <span className="truncate font-medium">{item.name}</span>
                          </span>
                          <span className="line-clamp-2 min-h-9 text-xs leading-[18px] whitespace-normal break-words text-muted-foreground">{item.description}</span>
                          <span className="mt-auto truncate text-xs text-muted-foreground">
                            {assignedNames(item).join(" · ") || t("No agents assigned")}
                          </span>
                        </Button>
                        {canManage(item) ? (
                          <Switch className="absolute top-4 right-4" checked={item.enabled} disabled={isToggling}
                            aria-label={t(item.enabled ? "Disable {{name}}" : "Enable {{name}}", { name: item.name })}
                            onCheckedChange={() => void toggle(item)} />
                        ) : <Badge variant="outline" className="absolute top-4 right-4 pointer-events-none">{t("Read only")}</Badge>}
                      </li>
                    ))}
                  </ul>
                </li>
              )
            })}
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
      {isBatchOpen && <SkillBatch skills={manageable} agents={agents} onClose={() => setIsBatchOpen(false)}
        onUpdate={(updated, deleted) => setSkills((old) => old.filter((item) => !deleted.has(item.slug))
          .map((item) => updated.get(item.slug) ?? item))}
        onRefresh={setSkills} />}
      {selection && <SkillEditor key={Array.isArray(selection) ? "uploads" : selection.revision}
        existingSlugs={skills.map((item) => item.slug)} onPrepare={prepare}
        item={selection} agents={agents} isAdmin={isAdmin} onReload={setSelection}
        defaultAgentId={search === initialSearch ? initialSearch : undefined}
        onClose={() => setSelection(null)} onSaved={() => {
          setSelection(null)
          setGeneration((v) => v + 1)
        }} />}
    </div>
  )
}
