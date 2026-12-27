import { useEffect, useState } from "react"
import { toast } from "sonner"

import { ApiError } from "@/api/client"
import { getMemory, updateMemory, type MemoryChange, type UserMemory } from "@/api/memory"
import { getAccessToken } from "@/api/session"
import { Button } from "@/components/ui/button"
import { FieldDescription, FieldError, FieldLabel } from "@/components/ui/field"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"

export function AccountMemory({ accessToken }: { accessToken: string }) {
  const { t } = useTranslation()
  const [attempt, setAttempt] = useState(0)
  const [memory, setMemory] = useState<UserMemory | null>()
  const [draft, setDraft] = useState<string | null>(null)
  const [confirm, setConfirm] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<"conflict" | "failed">()
  const busy = saving || error === "conflict"
  const size = new TextEncoder().encode(draft ?? "").length
  const tooLarge = size > 128 * 1024
  const dirty = draft !== null && draft !== memory?.content

  useEffect(() => {
    const controller = new AbortController()
    getMemory(accessToken, controller.signal).then((value) => {
      if (!controller.signal.aborted) setMemory(getAccessToken() === accessToken ? value : null)
    }).catch(() => {
      if (!controller.signal.aborted) setMemory(null)
    })
    return () => controller.abort()
  }, [accessToken, attempt])

  function reload() {
    setError(undefined)
    setDraft(null)
    setConfirm(false)
    setMemory(undefined)
    setAttempt((value) => value + 1)
  }

  async function save(change: MemoryChange) {
    if (!memory || busy) return
    setSaving(true)
    setError(undefined)
    try {
      const updated = await updateMemory(accessToken, { revision: memory.revision, ...change })
      if (getAccessToken() !== accessToken) return
      setMemory(updated)
      if ("content" in change) setDraft(null)
      setConfirm(false)
      toast.success(t("Saved"))
    } catch (reason) {
      setError(reason instanceof ApiError && reason.status === 409 ? "conflict" : "failed")
    } finally {
      setSaving(false)
    }
  }

  return (
    <section className="mt-6 grid gap-3" aria-labelledby="account-memory" aria-busy={memory === undefined || saving}>
      <h3 className="text-[16px] leading-snug font-semibold" id="account-memory">{t("Personal memory")}</h3>
      {memory === undefined && <FieldDescription role="status">{t("Loading…")}</FieldDescription>}
      {memory === null && (
        <div className="flex items-center gap-2">
          <FieldError>{t("Unable to load memory.")}</FieldError>
          <Button type="button" size="sm" variant="outline" onClick={reload}>{t("Retry")}</Button>
        </div>
      )}
      {memory && (
        <div className="grid min-w-0 gap-3 rounded-lg border border-border bg-card px-4 py-3.5 text-card-foreground">
          <div className="flex flex-wrap items-center gap-3">
            <span className="text-[13px] font-medium" id="memory-toggle">{t("Use memory across chats")}</span>
            {draft === null && (
              <Button type="button" size="sm" variant="outline" disabled={saving}
                onClick={() => setDraft(memory.content)}>{t("View memory")}</Button>
            )}
            <Switch className="ml-auto" aria-labelledby="memory-toggle" checked={memory.enable_memory}
              disabled={busy || confirm} onCheckedChange={(enabled) => void save({ enable_memory: enabled })} />
          </div>
          <FieldDescription>
            {t("The main agent can use your notes across projects and save details on request. Turning this off keeps your notes.")}
          </FieldDescription>
          {draft !== null && (
            <>
              <div className="grid gap-1">
                <FieldLabel htmlFor="memory-notes" className="text-xs text-muted-foreground">/agents/MEMORY.md</FieldLabel>
                <Textarea id="memory-notes" value={draft} disabled={saving || confirm} aria-invalid={tooLarge}
                  className="max-h-72 min-h-36 font-mono text-[13px] leading-5"
                  placeholder={t("No memory saved yet. Add the preferences you want the agent to remember.")}
                  onChange={(event) => setDraft(event.target.value)} />
                <FieldDescription>{t("{{bytes}} B of 128 KiB · The agent reads up to 24 KiB.", { bytes: size })}</FieldDescription>
                {tooLarge && <FieldError>{t("Memory exceeds 128 KiB.")}</FieldError>}
              </div>
              {confirm ? (
                <div className="flex flex-wrap items-center justify-end gap-2">
                  <span className="mr-auto text-sm">{t("Permanently clear all saved notes?")}</span>
                  <Button type="button" variant="ghost" disabled={saving} onClick={() => setConfirm(false)}>{t("Cancel")}</Button>
                  <Button type="button" variant="destructive" disabled={busy}
                    onClick={() => void save({ content: "" })}>{t("Confirm clear")}</Button>
                </div>
              ) : (
                <div className="flex flex-wrap justify-end gap-2">
                  {memory.content && (
                    <Button type="button" variant="destructive" className="mr-auto" disabled={busy}
                      onClick={() => setConfirm(true)}>{t("Clear memory")}</Button>
                  )}
                  <Button type="button" variant="ghost" disabled={saving} onClick={() => setDraft(null)}>
                    {t(dirty ? "Cancel" : "Close")}
                  </Button>
                  <Button type="button" disabled={!dirty || tooLarge || busy}
                    onClick={() => draft.trim() ? void save({ content: draft }) : setConfirm(true)}>
                    {t(saving ? "Saving..." : "Save memory")}
                  </Button>
                </div>
              )}
            </>
          )}
          {error === "failed" && <FieldError>{t("Unable to save memory. Try again.")}</FieldError>}
          {error === "conflict" && <>
            <FieldError>{t("Memory changed elsewhere. Copy any edits before reloading.")}</FieldError>
            <Button type="button" variant="outline" onClick={reload}>{t("Reload memory")}</Button>
          </>}
        </div>
      )}
    </section>
  )
}
