import { useMemo, useState } from "react"
import { JSON_SCHEMA, load } from "js-yaml"
import { XIcon } from "lucide-react"

import type { SkillDraft } from "@/api/skill"
import { FileTypeIcon } from "@/components/common/FileTypeIcon"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import { BundledSkillFile, validInstallationName } from "./skill-catalog"

export interface SkillUpload {
  file: File
  draft?: SkillDraft
  error?: string
  installed?: boolean
}

interface Props {
  items: Array<SkillUpload & { conflict?: string }>
  isBusy: boolean
  onRemove: (file: File) => void
  onRetry: (file: File, replacement?: BundledSkillFile) => void
}

const groups = { tool_dependencies: "Tools", mcp_dependencies: "MCP", skill_dependencies: "Skills" }

function readDependencies(content: string) {
  const header = /^---[ \t]*\n([\s\S]+?)\n---[ \t]*\n/.exec(content)
  if (!header) return null
  try {
    const data = load(header[1], { schema: JSON_SCHEMA })
    if (!data || typeof data !== "object") return null
    const dependencies = []
    for (const [key, label] of Object.entries(groups)) {
      if (!Object.hasOwn(data, key)) continue
      const values: unknown = Reflect.get(data, key)
      if (!Array.isArray(values) || values.some((entry) => typeof entry !== "string" || !entry.trim())) return null
      if (values.length) dependencies.push({ label, values: [...new Set<string>(values)] })
    }
    return dependencies
  } catch {
    return null
  }
}

function PackagePreview({ draft }: { draft: SkillDraft }) {
  const { t } = useTranslation()
  const dependencies = useMemo(() => readDependencies(draft.content), [draft.content])
  return (
    <div className="mt-2 space-y-3">
      <p className="text-sm break-words">{draft.description}</p>
      <p className="text-xs text-muted-foreground">
        {t("Review the package before installing. Draft expires at {{time}}.", { time: new Date(draft.expires_at).toLocaleString() })}
      </p>
      <section aria-label={t("Declared dependencies")} className="space-y-1 text-xs">
        <h4 className="font-medium">{t("Declared dependencies")}</h4>
        {dependencies === null ? <p>{t("Could not read all dependencies. Check SKILL.md.")}</p>
          : dependencies.length === 0 ? <p className="text-muted-foreground">{t("No dependencies declared")}</p>
          : <>
            {dependencies.map(({ label, values }) => (
              <p key={label} className="break-words"><strong>{t(label)}</strong> · {values.join(", ")}</p>
            ))}
            <p className="text-muted-foreground">{t("Dependencies are listed for review. Installation does not add tools, MCP services or other skills.")}</p>
          </>}
      </section>
      <div className="grid min-w-0 gap-3 sm:grid-cols-[minmax(0,30%)_minmax(0,1fr)]">
        <div className="space-y-2">
          <h4 className="text-xs font-medium">{t("Package files ({{count}})", { count: draft.files.length + 1 })}</h4>
          <ul className="max-h-40 space-y-2 overflow-y-auto font-mono text-xs">
            {["SKILL.md", ...draft.files].map((path) => (
              <li key={path} className="flex items-center gap-2 break-all"><FileTypeIcon name={path} className="size-4" />{path}</li>
            ))}
          </ul>
        </div>
        <Textarea className="h-48 resize-y font-mono text-xs leading-relaxed field-sizing-fixed"
          aria-label="SKILL.md" readOnly value={draft.content} />
      </div>
      {draft.content_hash && <p className="break-all font-mono text-xs text-muted-foreground">SHA-256 · {draft.content_hash}</p>}
    </div>
  )
}

function InstallationName({ file, onRetry, isBusy }: Pick<Props, "onRetry" | "isBusy"> & { file: BundledSkillFile }) {
  const { t } = useTranslation()
  const [name, setName] = useState<string | null>(null)
  const valid = name !== null && validInstallationName(name)
  return (
    <Dialog open={name !== null} onOpenChange={open => { if (!open) setName(null) }}>
      <Button size="sm" variant="outline" disabled={isBusy} aria-haspopup="dialog"
        aria-label={t("Change installation name for {{name}}", { name: file.slug })}
        onClick={() => setName(file.slug)}>{t("Change installation name")}</Button>
      {name !== null && (
        <DialogContent overlayClassName="z-[120]" className="z-[121] max-w-md" forceRenderOverlay>
          <DialogHeader>
            <DialogTitle>{t("Change installation name")}</DialogTitle>
            <DialogDescription>
              {t("Choose a unique name for this copy. Review the updated SKILL.md before confirming installation.")}
            </DialogDescription>
          </DialogHeader>
          <form className="space-y-4" onSubmit={event => {
            event.preventDefault()
            if (isBusy || !valid || name === file.slug) return
            setName(null)
            onRetry(file, new BundledSkillFile(file.entry, name))
          }}>
            <Label className="grid gap-2">{t("Installation name")}
              <Input autoFocus value={name} aria-invalid={!valid} onChange={event => setName(event.target.value)} />
            </Label>
            <p className={valid ? "text-xs text-muted-foreground" : "text-xs text-destructive"}>
              {t("Use 1–64 lowercase letters or digits with single hyphens between words.")}
            </p>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setName(null)}>{t("Cancel")}</Button>
              <Button type="submit" disabled={isBusy || !valid || name === file.slug}>{t("Prepare again")}</Button>
            </DialogFooter>
          </form>
        </DialogContent>
      )}
    </Dialog>
  )
}

export function SkillInstallPreview({ items, isBusy, onRemove, onRetry }: Props) {
  const { t } = useTranslation()
  return (
    <div className="space-y-2">
      {items.map(({ file, draft, conflict, error, installed }, index) => (
        <Collapsible key={draft?.id ?? index} defaultOpen={items.length === 1 || (file instanceof BundledSkillFile && file.slug !== file.entry.slug)}
          className="rounded-lg border p-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="min-w-0 flex-1 truncate text-sm font-medium" title={file.name}>
              {draft ? `${draft.slug} · ${file.name}` : file.name}
            </span>
            {draft?.version && <Badge variant="secondary">{draft.version}</Badge>}
            {installed && <Badge variant="success">{t("Installed")}</Badge>}
            {draft && <CollapsibleTrigger render={<Button variant="outline" size="sm" />}>
              {t("Package details")}
            </CollapsibleTrigger>}
            {file instanceof BundledSkillFile && !installed && (
              <InstallationName file={file} onRetry={onRetry} isBusy={isBusy} />
            )}
            {error && <Button size="sm" variant="outline" disabled={isBusy} onClick={() => onRetry(file)}>{t("Prepare again")}</Button>}
            {!installed && items.length > 1 && (
              <Button size="icon-sm" variant="ghost" aria-label={t("Remove {{file}}", { file: file.name })}
                disabled={isBusy} onClick={() => onRemove(file)}><XIcon aria-hidden="true" /></Button>
            )}
          </div>
          {(conflict || error) && <p role="alert" className="mt-1 break-words text-xs text-destructive">{conflict || error}</p>}
          {draft && <CollapsibleContent><PackagePreview draft={draft} /></CollapsibleContent>}
        </Collapsible>
      ))}
    </div>
  )
}
