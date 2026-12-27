import { useEffect, useState } from "react"
import { BookCheck, ChevronDown, ClipboardList, X } from "lucide-react"

import { confirmSkillTool, readSkillTool, type SkillToolReview } from "@/api/skill-tools"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import type { ToolExecutionStatus } from "../types"
import { fields, parseJson, text, textBlock } from "./tool-results/tool-output"

interface Props {
  action: SkillToolReview["action"]
  input: Record<string, unknown>
  output: unknown
  status: ToolExecutionStatus
  statusLabel: string
  error: unknown
}

export function SkillSessionTool({ action, input, output, status, statusLabel, error }: Props) {
  const { t } = useTranslation()
  const result = parseJson(textBlock(output))
  const data = fields(result)
  const install = action === "install_skill"
  const label = install ? t("Install skill") : t("Record improvement")
  const names = Array.isArray(input.skill_names) ? input.skill_names.filter(name => typeof name === "string") : []
  const summary = install ? names.join("、") || text(data.slug) || text(input.source) : ""
  const failed = !!error || status === "error" || /^(错误：|安装异常：|安装失败 \()/m.test(text(result))
  const complete = status === "completed" && !failed
  const id = complete && /^[a-f0-9]{32}$/.test(text(data.id)) ? text(data.id) : ""
  const [open, setOpen] = useState(false)
  const [review, setReview] = useState<SkillToolReview>()
  const [message, setMessage] = useState("")
  const [submitting, setSubmitting] = useState(false)
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    if (!open || !id) return
    const controller = new AbortController()
    const { signal } = controller
    setMessage("")
    setReview(undefined)
    readSkillTool(id, signal).then(value => {
      if (signal.aborted) return
      if (value.action !== action) throw new Error(t("Tool receipt does not match this action."))
      setReview(value)
    }).catch(cause => {
      if (!signal.aborted) setMessage(cause instanceof Error ? cause.message : t("Request failed"))
    })
    return () => controller.abort()
  }, [open, id, action, retry, t])

  async function confirm() {
    if (!id || submitting || review?.action !== "install_skill" || review.status !== "pending") return
    setSubmitting(true)
    setMessage("")
    try {
      setReview(await confirmSkillTool(id))
    } catch (cause) {
      setMessage(cause instanceof Error ? cause.message : t("Request failed"))
    } finally {
      setSubmitting(false)
    }
  }

  const stage = review?.status ?? text(data.status)
  const receiptStatus = install
    ? stage === "confirmed" ? t("Installation confirmed")
      : id ? t("Review installation") : result === "未发现需要安装的 Skill" ? t("No skills found") : statusLabel
    : data.saved === true ? t("Improvement saved") : statusLabel
  const state = failed ? t("Failed") : complete ? receiptStatus : statusLabel
  const Icon = failed ? X : install ? BookCheck : ClipboardList
  const details = text(error) || text(result) || (!install ? text(input.reason) : "")
  return (
    <div className="min-w-0 text-xs text-muted-foreground">
      <Button variant="ghost" disabled={submitting} aria-expanded={open} onClick={() => setOpen(!open)}
        aria-label={[label, summary, state].filter(Boolean).join(" ")}
        className="h-auto w-full min-w-0 justify-start gap-2 px-0 py-1 text-left font-normal hover:bg-transparent">
        {submitting || status === "running" || status === "pending" ? <Spinner /> :
          <Icon className={failed ? "size-3.5 text-destructive" : "size-3.5"} />}
        <span className="text-[13px] font-medium">{label}</span>
        {summary && <span className="max-w-[45%] truncate font-mono text-xs" title={summary}>{summary}</span>}
        <span className="min-w-0 truncate text-xs" aria-live="polite">{state}</span>
        <ChevronDown className="ml-auto size-3.5" />
      </Button>
      {open && <div className="mt-1 space-y-2 rounded-lg border bg-card p-3 text-card-foreground">
        {message && <div role="alert" className="flex flex-wrap items-center gap-2 text-destructive">
          <span className="break-words">{message}</span>
          <Button size="sm" variant="outline" onClick={() => setRetry(value => value + 1)}>{t("Retry")}</Button>
        </div>}
        {id && !message && !review && <Spinner />}
        {!id && <p className="whitespace-pre-wrap break-words">{details || state}</p>}
        {review?.action === "mark_for_improvement" && (
          <p className="whitespace-pre-wrap break-words">{review.reason}</p>
        )}
        {review?.action === "install_skill" && <>
          <p className="break-all font-medium">{review.slug} · {review.agent_slug}</p>
          <p className="break-all font-mono text-muted-foreground">{review.source}</p>
          {review.status === "pending" && <>
            <p>{t("Confirm to install privately for {{agent}}. Available on the next run.", { agent: review.agent_slug })}</p>
            <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted p-2">{review.content}</pre>
            {!!review.files?.length && (
              <ul className="max-h-28 overflow-auto font-mono">
                {review.files.map(path => <li key={path} className="break-all">{path}</li>)}
              </ul>
            )}
            {review.expires_at && <p className="text-muted-foreground">
              {t("Draft expires at {{time}}", { time: new Date(review.expires_at).toLocaleString() })}
            </p>}
            <Button size="sm" disabled={submitting || !!message} onClick={() => void confirm()}>
              {submitting && <Spinner />}{t("Confirm private installation")}
            </Button>
          </>}
        </>}
      </div>}
    </div>
  )
}
