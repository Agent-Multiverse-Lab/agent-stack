import { useEffect, useState } from "react"
import { FilePlusIcon } from "lucide-react"

import { readSkillFile, type SkillDetail } from "@/api/skill"
import { FileTypeIcon } from "@/components/common/FileTypeIcon"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"

interface Props {
  skill: SkillDetail
  canEdit: boolean
  isBusy: boolean
  changes: Map<string, string>
  onChange: (changes: Map<string, string>) => void
  onDiscardFile: (path: string, discard: () => void) => void
}

const manifest = "SKILL.md"

function canAddFile(path: string, paths: string[]) {
  const parts = path.split("/")
  return paths.length < 128 && path.length <= 512 && parts.length <= 16 && !/[\\:]/.test(path) &&
    parts.every((part) => part && part !== "." && part !== ".." && part !== manifest && new TextEncoder().encode(part).length <= 255) &&
    !paths.some((file) => file === path || file.startsWith(path + "/") || path.startsWith(file + "/"))
}

export function SkillFiles({ skill, canEdit, isBusy, changes, onChange, onDiscardFile }: Props) {
  const { t } = useTranslation()
  const [active, setActive] = useState(manifest)
  const [originals, setOriginals] = useState(() => new Map<string, string | null>([[manifest, skill.content]]))
  const [error, setError] = useState("")
  const [attempt, setAttempt] = useState(0)
  const [newPath, setNewPath] = useState<string | null>(null)
  const paths = [...new Set([manifest, ...skill.files, ...changes.keys()])]
  const content = changes.get(active) ?? originals.get(active)
  const isLoading = content === undefined

  useEffect(() => {
    if (!isLoading) return
    const controller = new AbortController()
    const { signal } = controller
    readSkillFile(skill.slug, active, signal).then((value) => {
      if (!signal.aborted) setOriginals((old) => new Map(old).set(active, value))
    }).catch((cause) => {
      if (!signal.aborted) setError(cause instanceof Error ? cause.message : t("Request failed"))
    })
    return () => controller.abort()
  }, [active, isLoading, skill.slug, attempt, t])

  function select(path: string) {
    if (active === path) return
    setError("")
    setActive(path)
  }

  function edit(text: string) {
    const next = new Map(changes)
    if (text === originals.get(active)) next.delete(active)
    else next.set(active, text)
    onChange(next)
  }

  const path = newPath?.trim() ?? ""
  const valid = canAddFile(path, paths)
  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-medium">{t("Package files ({{count}})", { count: paths.length })}</h3>
        {canEdit && <Button size="sm" variant="ghost" disabled={isBusy || newPath !== null || paths.length >= 128}
          onClick={() => setNewPath("")}><FilePlusIcon aria-hidden="true" />{t("New file")}</Button>}
      </div>
      {newPath !== null && (
        <form className="space-y-1" onSubmit={(event) => {
          event.preventDefault()
          if (!valid || isBusy) return
          onChange(new Map(changes).set(path, ""))
          select(path)
          setNewPath(null)
        }}>
          <div className="flex items-center gap-2">
            <Input autoFocus placeholder="references/guide.md" aria-label={t("Relative file path")}
              disabled={isBusy} value={newPath} onChange={(event) => setNewPath(event.target.value)} />
            <Button type="submit" disabled={isBusy || !valid}>{t("Create")}</Button>
            <Button variant="ghost" type="button" onClick={() => setNewPath(null)}>{t("Cancel")}</Button>
          </div>
          {path && !valid && <p role="alert" className="text-xs text-destructive">
            {t("Choose a new relative path, such as references/guide.md.")}
          </p>}
        </form>
      )}
      <div className="grid min-w-0 gap-2 sm:grid-cols-[minmax(0,28%)_minmax(0,1fr)]">
        <div className="flex max-h-32 flex-col gap-1 overflow-y-auto p-1 sm:max-h-72">
          {paths.map((file) => (
            <Button key={file} variant={file === active ? "secondary" : "ghost"} aria-pressed={file === active}
              className="h-8 justify-start gap-2 px-2 text-xs" title={file} aria-label={file} disabled={isBusy}
              onClick={() => select(file)}>
              <FileTypeIcon name={file} className="size-4" />
              <span className="truncate">{file}</span>
              {changes.has(file) && <span className="ml-auto text-primary" title={t("Unsaved changes")}>●</span>}
            </Button>
          ))}
        </div>
        <div className="min-w-0 space-y-2">
          <div className="flex min-h-6 items-center justify-between gap-2">
            <span className="break-all font-mono text-xs text-muted-foreground">{active}</span>
            {changes.has(active) && <Button variant="ghost" size="sm" disabled={isBusy} onClick={() => onDiscardFile(active, () => {
              const next = new Map(changes)
              next.delete(active)
              if (!originals.has(active)) select(manifest)
              onChange(next)
            })}>{t("Discard file changes")}</Button>}
          </div>
          {error ? (
            <div role="alert" className="space-x-2 text-sm text-destructive">
              <span>{error}</span>
              <Button variant="outline" size="sm" onClick={() => {
                setError("")
                setAttempt((value) => value + 1)
              }}>{t("Retry")}</Button>
            </div>
          ) : isLoading ? (
            <p role="status" className="text-sm text-muted-foreground">{t("Loading…")}</p>
          ) : content === null ? (
            <p className="text-sm text-muted-foreground">{t("Only UTF-8 text files can be edited. Export the ZIP to view this file.")}</p>
          ) : (
            <Textarea key={active} aria-label={active} spellCheck={false}
              className="h-64 resize-y font-mono text-xs leading-relaxed field-sizing-fixed"
              readOnly={!canEdit || isBusy} value={content} onChange={(event) => edit(event.target.value)} />
          )}
        </div>
      </div>
    </section>
  )
}
