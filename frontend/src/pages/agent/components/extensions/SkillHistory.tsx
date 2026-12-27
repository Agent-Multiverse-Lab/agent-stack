import { useState } from "react"
import { ArrowRightIcon, ChevronDownIcon, HistoryIcon, RefreshCwIcon, Trash2Icon } from "lucide-react"
import { toast } from "sonner"

import { ApiError } from "@/api/client"
import type { SkillDetail } from "@/api/skill"
import {
  compareSkillVersion, deleteSkillVersion, listSkillVersions, releaseSkillVersion, restoreSkillVersion,
  type SkillFileChange, type SkillVersion,
} from "@/api/skill-history"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { useTranslation } from "@/i18n"

interface Props {
  item: SkillDetail
  isDirty: boolean
  isBusy: boolean
  isConflict: boolean
  onSubmit: (action: () => Promise<void>) => Promise<void>
  onRestored: () => void
}

const changeLabels = { added: "Added", removed: "Removed", modified: "Modified" }

function FileChanges({ files }: { files: SkillFileChange[] }) {
  const { t } = useTranslation()
  if (!files.length) return <p className="text-muted-foreground">{t("No file changes")}</p>
  return (
    <ul className="space-y-3">
      {files.map((file) => (
        <li key={file.path} className="space-y-1.5">
          <div className="flex items-start gap-2">
            <Badge variant="secondary">{t(changeLabels[file.status])}</Badge>
            <bdi className="break-all font-mono">{file.path}</bdi>
          </div>
          {file.diff && (
            <pre dir="ltr" className="max-h-64 overflow-auto rounded-md bg-muted py-1 text-xs leading-5">
              {file.diff.length > 16384 ? file.diff : file.diff.split("\n").map((line, index) => (
                <span key={index} className={line.startsWith("+") ? "block bg-success-muted px-2"
                  : line.startsWith("-") ? "block bg-destructive-muted px-2" : "block px-2"}>{line}</span>
              ))}
            </pre>
          )}
          {file.binary && <p className="text-muted-foreground">{t("Binary file")}</p>}
          {file.truncated && <p className="text-muted-foreground">{t("Diff exceeds the preview limit.")}</p>}
        </li>
      ))}
    </ul>
  )
}

export function SkillHistory({ item, isDirty, isBusy, isConflict, onSubmit, onRestored }: Props) {
  const { t } = useTranslation()
  const [versions, setVersions] = useState<SkillVersion[] | null>(null)
  const [comparison, setComparison] = useState<{ source: string, target: string, files?: SkillFileChange[] } | null>(null)
  const [confirmation, setConfirmation] = useState<{ action: "restore" | "delete", version: string } | null>(null)
  const disabled = isBusy || isConflict
  const isReleased = versions?.some((row) => row.content_hash === item.content_hash)

  async function load() {
    setComparison(null)
    setVersions(null)
    const result = await listSkillVersions(item)
    // 刷新版本列表不能让编辑器跳过外部修改的修订校验。
    if (result.revision !== item.revision) throw new ApiError(t("This skill changed. Reload before continuing."), 409)
    setVersions(result.versions)
  }

  async function release() {
    try {
      await releaseSkillVersion(item)
      toast.success(t("Version published"))
    } catch (cause) {
      // 并发发版也返回 409。仅在当前包修订变化时要求重载编辑器。
      if (!(cause instanceof ApiError) || cause.status !== 409) throw cause
      toast.error(cause.message)
    }
    await load()
  }

  async function confirm() {
    if (!confirmation) return
    const { action, version } = confirmation
    setConfirmation(null)
    if (action === "restore") {
      await restoreSkillVersion(item, version)
      toast.success(t("Version restored"))
      onRestored()
    } else {
      await deleteSkillVersion(item, version)
      toast.success(t("Version deleted"))
      await load()
    }
  }

  function compare(source: string, target = "") {
    setComparison({ source, target })
    void onSubmit(async () => {
      const { files } = await compareSkillVersion(item, source, target)
      setComparison({ source, target, files })
    })
  }

  return (
    <Collapsible className="text-xs" onOpenChange={(open) => {
      if (open && !isConflict) void onSubmit(load)
    }}>
      <CollapsibleTrigger disabled={isBusy} className="flex w-full cursor-pointer items-center gap-2 py-1 text-sm font-medium aria-expanded:[&>svg:last-child]:rotate-180">
        <HistoryIcon aria-hidden="true" className="size-4 text-muted-foreground" />
        {t("Version history")}
        <ChevronDownIcon aria-hidden="true" className="ml-auto size-4" />
      </CollapsibleTrigger>
      <CollapsibleContent className="mt-2 space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <p className="min-w-36 flex-1 text-muted-foreground">
            {isDirty ? t("Save or discard changes before publishing or restoring.")
              : t("Publish a snapshot of all saved files.")}
          </p>
          <Button size="sm" disabled={disabled || isDirty || !versions || isReleased} onClick={() => void onSubmit(release)}>
            {t(isReleased ? "Already published" : "Publish version")}
          </Button>
          <Button size="icon-sm" variant="outline" aria-label={t("Refresh")} disabled={disabled} onClick={() => void onSubmit(load)}>
            <RefreshCwIcon aria-hidden="true" />
          </Button>
        </div>
        {isBusy && <p role="status" className="text-muted-foreground">{t("Loading…")}</p>}
        {versions?.length === 0 && <p className="text-muted-foreground">{t("No published versions")}</p>}
        <ul className="divide-y">
          {versions?.map(({ version, created_at, content_hash }) => (
            <li key={version} className="space-y-2 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <div className="mr-auto space-y-1">
                  <div className="flex items-center gap-2">
                    <code>{version}</code>
                    {item.content_hash === content_hash && <Badge variant="secondary">{t("Current")}</Badge>}
                  </div>
                  <time className="block text-muted-foreground" dateTime={created_at}>{new Date(created_at).toLocaleString()}</time>
                </div>
                <Button size="sm" variant="ghost" disabled={disabled} aria-expanded={comparison?.source === version}
                  onClick={() => comparison?.source === version ? setComparison(null) : compare(version)}>
                  {t("Compare")}
                </Button>
                <Button size="sm" variant="outline" disabled={disabled || isDirty || item.content_hash === content_hash}
                  onClick={() => setConfirmation({ action: "restore", version })}>
                  {t("Restore")}
                </Button>
                <Button size="icon-sm" variant="ghost" disabled={disabled} aria-label={t("Delete version {{version}}", { version })}
                  onClick={() => setConfirmation({ action: "delete", version })}>
                  <Trash2Icon aria-hidden="true" className="text-destructive" />
                </Button>
              </div>
              {comparison?.source === version && (
                <div className="space-y-3 pb-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <code>{version}</code>
                    <ArrowRightIcon aria-hidden="true" className="size-3.5 text-muted-foreground" />
                    <Select value={comparison.target} disabled={disabled} onValueChange={(target) => compare(version, target ?? "")}>
                      <SelectTrigger aria-label={t("Compare with")} className="h-7 text-xs">
                        <SelectValue>{comparison.target || t("Current saved files")}</SelectValue>
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="">{t("Current saved files")}</SelectItem>
                        {versions.filter((row) => row.version !== version).map((row) => (
                          <SelectItem key={row.version} value={row.version}>{row.version}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  {comparison.files && <FileChanges files={comparison.files} />}
                </div>
              )}
            </li>
          ))}
        </ul>
      </CollapsibleContent>
      {confirmation && (
        <Dialog open onOpenChange={(open) => { if (!open) setConfirmation(null) }}>
          <DialogContent overlayClassName="z-[120]" className="z-[121] max-w-sm" forceRenderOverlay>
            <DialogTitle>{t(confirmation.action === "restore" ? "Restore {{version}}?" : "Delete {{version}}?", { version: confirmation.version })}</DialogTitle>
            <DialogDescription>
              {confirmation.action === "restore"
                ? t("This replaces all saved files. Publish a version first to keep your current files. Access and assigned agents stay the same.")
                : t("This permanently deletes the snapshot. Current files stay the same.")}
            </DialogDescription>
            <DialogFooter>
              <Button variant="outline" onClick={() => setConfirmation(null)}>{t("Cancel")}</Button>
              <Button variant="destructive" disabled={disabled || (confirmation.action === "restore" && isDirty)}
                onClick={() => void onSubmit(confirm)}>
                {t(confirmation.action === "restore" ? "Restore" : "Delete")}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </Collapsible>
  )
}
