import { useEffect, useState } from "react"
import { BarChart3, ClipboardList, Download, Link2, Play, Plus, RefreshCw, RotateCcw, Sparkles, Trash2, Upload } from "lucide-react"
import { toast } from "sonner"

import { ApiError } from "@/api/client"
import {
  cancelEvaluationJob, deleteEvaluationDataset, deleteEvaluationRun, downloadEvaluationDataset,
  listEvaluationDatasets, listEvaluationRuns, resumeEvaluationDataset,
  type EvaluationDataset, type EvaluationRun,
} from "@/api/knowledge-evaluation"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { formatDateTime } from "@/pages/knowledge/lib/format"
import { isActive, isReady } from "./benchmark"
import { EvaluationDetail } from "./EvaluationDetail"
import { EvaluationForms } from "./EvaluationForms"

interface Props {
  kbId: string
  canManage: boolean
  supportsDocuments: boolean
  active: boolean
}

type Confirmation = { kind: "dataset" | "run" | "cancel"; id: string; name: string }
type Form = { mode: "upload" | "generate" | "run"; datasetId?: string }
type JobStatus = EvaluationRun["status"] | null

function Status({ status, cancelling }: { status: JobStatus; cancelling: boolean }) {
  const { t } = useTranslation()
  const labels = {
    pending: t("Pending"), running: t("Running"), completed: t("Completed"),
    failed: t("Failed"), cancelled: t("Cancelled"),
  }
  return <Badge variant={status === "failed" ? "destructive" : !status || status === "completed" ? "success" : "secondary"}>
    {isActive(status) && <Spinner />}
    {cancelling && isActive(status) ? t("Cancelling") : labels[status ?? "completed"]}
  </Badge>
}

function score(value?: number | null) {
  return typeof value === "number" ? `${(value * 100).toFixed(1)}%` : "—"
}

function useEvaluationLists(kbId: string, active: boolean) {
  const { t } = useTranslation()
  const [lists, setLists] = useState<{ datasets: EvaluationDataset[]; runs: EvaluationRun[] }>()
  const [version, setVersion] = useState(0)
  const [error, setError] = useState("")

  useEffect(() => {
    if (!active) return
    let current = true
    let timer: ReturnType<typeof setTimeout>
    async function load() {
      try {
        const [datasets, runs] = await Promise.all([listEvaluationDatasets(kbId), listEvaluationRuns(kbId)])
        if (!current) return
        setLists({ datasets, runs })
        setError("")
        if (datasets.some(d => isActive(d.generation_status)) || runs.some(r => isActive(r.status))) {
          timer = setTimeout(load, 2500)
        }
      } catch (caught) {
        if (!current) return
        if (caught instanceof ApiError && [401, 403, 404].includes(caught.status)) setLists(undefined)
        setError(caught instanceof Error ? caught.message : t("Request failed"))
      }
    }
    void load()
    return () => { current = false; clearTimeout(timer) }
  }, [kbId, active, version, t])

  return { lists, error, refresh: () => setVersion(value => value + 1) }
}

export function EvaluationWorkspace({ kbId, canManage, supportsDocuments, active }: Props) {
  const { t } = useTranslation()
  const { lists, error, refresh } = useEvaluationLists(kbId, active)
  const [detail, setDetail] = useState<{ datasetId: string; runId?: string }>()
  const [form, setForm] = useState<Form>()
  const [confirm, setConfirm] = useState<Confirmation>()
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState("")
  const { datasets = [], runs = [] } = lists ?? {}
  const byId = new Map(datasets.map(item => [item.dataset_id, item]))
  const referenced = new Set(runs.map(item => item.dataset_id))
  const selected = detail && byId.get(detail.datasetId)
  const ready = datasets.filter(isReady)

  function ask(action: Confirmation) {
    setActionError("")
    setConfirm(action)
  }

  async function copyLink() {
    const link = new URL(window.location.href)
    link.search = "?tab=evaluation"
    link.hash = ""
    try {
      await navigator.clipboard.writeText(link.href)
      toast.success(t("Evaluation link copied"))
    } catch { toast.error(t("Could not copy evaluation link")) }
  }

  async function handleConfirm() {
    if (!confirm || busy) return
    setBusy(true)
    setActionError("")
    try {
      if (confirm.kind === "cancel") await cancelEvaluationJob(kbId, confirm.id)
      else if (confirm.kind === "dataset") await deleteEvaluationDataset(confirm.id)
      else await deleteEvaluationRun(kbId, confirm.id)
      setConfirm(undefined)
      refresh()
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : t("Request failed"))
    } finally { setBusy(false) }
  }

  async function handleDataset(item: EvaluationDataset, resume: boolean) {
    if (busy) return
    setBusy(true)
    try {
      if (resume) {
        await resumeEvaluationDataset(kbId, item.dataset_id)
        refresh()
      } else await downloadEvaluationDataset(item)
    } catch (caught) { toast.error(caught instanceof Error ? caught.message : t("Request failed")) }
    finally { setBusy(false) }
  }

  const action = confirm?.kind === "cancel" ? t("Cancel task") : confirm?.kind === "run" ? t("Delete run") : t("Delete benchmark")
  return <div className="flex h-full min-h-0 flex-col">
    {error && <div role="alert" className="mx-(--page-padding) mt-4 flex items-center justify-between gap-3 text-sm text-destructive">
      {error}<Button size="sm" variant="outline" onClick={refresh}>{t("Retry")}</Button>
    </div>}
    {!lists ? !error && <div className="grid flex-1 place-items-center" role="status"><Spinner /></div>
      : selected ? <EvaluationDetail key={selected.dataset_id} kbId={kbId} dataset={selected}
        initialRunId={detail?.runId} runs={runs.filter(run => run.dataset_id === selected.dataset_id)} onBack={() => setDetail(undefined)} />
      : <div className="min-h-0 flex-1 space-y-8 overflow-auto p-(--page-padding) text-sm">
        <section aria-label={t("Benchmarks")}>
          <header className="mb-3 flex flex-wrap items-center gap-2">
            <h2 className="font-semibold">{t("Benchmarks")}</h2><Badge>{datasets.length}</Badge>
            <Button size="icon-sm" variant="ghost" aria-label={t("Refresh")} onClick={refresh}><RefreshCw /></Button>
            <Button size="icon-sm" variant="ghost" aria-label={t("Copy evaluation link")} title={t("Copy evaluation link")} onClick={copyLink}><Link2 /></Button>
            {canManage && <div className="ml-auto flex flex-wrap gap-2">
              <Button variant="outline" onClick={() => setForm({ mode: "upload" })}><Upload />{t("Upload benchmark")}</Button>
              {supportsDocuments && <Button variant="outline" onClick={() => setForm({ mode: "generate" })}>
                <Sparkles />{t("Generate benchmark")}
              </Button>}
            </div>}
          </header>
          {!datasets.length && <Empty className="gap-2">
            <EmptyMedia variant="icon"><ClipboardList /></EmptyMedia>
            <EmptyTitle>{t("No benchmarks yet")}</EmptyTitle>
            {canManage && <EmptyDescription>{t("Upload questions in JSONL to compare retrieval and answer quality across runs.")}</EmptyDescription>}
          </Empty>}
          <ul className="divide-y divide-border">
            {datasets.map(item => {
              const readyToRun = isReady(item)
              const inUse = referenced.has(item.dataset_id)
              const generating = isActive(item.generation_status)
              const jobId = item.generation_job_id
              return <li key={item.dataset_id} className="flex flex-wrap items-center gap-x-4 gap-y-2 py-3">
                <div className="min-w-40 flex-1">
                  <div className="flex items-center gap-2">
                    <Button variant="link" size="sm" disabled={!item.count} className="min-w-0 shrink px-0 text-sm font-medium"
                      onClick={() => setDetail({ datasetId: item.dataset_id })}>
                      <span className="truncate" title={item.name}>{item.name}</span>
                    </Button>
                    <Status status={item.generation_status} cancelling={item.cancel_requested} />
                  </div>
                  {item.description && <p className="mt-1 truncate text-xs text-muted-foreground" title={item.description}>{item.description}</p>}
                  {item.generation_error && <p className="mt-1 text-xs wrap-anywhere text-destructive">{item.generation_error}</p>}
                </div>
                <div className="space-y-1 text-xs">
                  <div className="flex gap-1.5">
                    {item.has_gold_chunks && <Badge>{t("Reference chunks")}</Badge>}
                    {item.has_gold_answers && <Badge>{t("Reference answer")}</Badge>}
                    {!item.has_gold_chunks && !item.has_gold_answers && !!item.count && <Badge>{t("Queries only")}</Badge>}
                  </div>
                  <p className="text-muted-foreground tabular-nums">
                    {item.generation_mode && <>{item.count} / </>}{t("{{count}} questions", { count: item.target_count })} · {formatDateTime(item.created_at)}
                  </p>
                </div>
                <div className="flex items-center gap-1">
                  {canManage && readyToRun && <Button size="sm" variant="ghost" onClick={() => setForm({ mode: "run", datasetId: item.dataset_id })}>
                    <Play />{t("Run evaluation")}
                  </Button>}
                  {canManage && item.can_resume && <Button size="sm" variant="outline" disabled={busy} onClick={() => handleDataset(item, true)}>
                    <RotateCcw />{t("Resume generation")}
                  </Button>}
                  {canManage && generating && jobId && <Button size="sm" variant="ghost" disabled={busy || item.cancel_requested}
                    onClick={() => ask({ kind: "cancel", id: jobId, name: item.name })}>{t("Cancel task")}</Button>}
                  <Button size="icon-sm" variant="ghost" disabled={busy || !readyToRun} aria-label={t("Download {{name}}", { name: item.name })}
                    title={t("Download")} onClick={() => handleDataset(item, false)}><Download /></Button>
                  {canManage && <Button size="icon-sm" variant="ghost" className="text-destructive" disabled={busy || generating || inUse}
                    aria-label={t("Delete benchmark {{name}}", { name: item.name })}
                    title={inUse ? t("Delete associated runs first") : t("Delete benchmark")}
                    onClick={() => ask({ kind: "dataset", id: item.dataset_id, name: item.name })}><Trash2 /></Button>}
                </div>
              </li>
            })}
          </ul>
        </section>
        <section aria-label={t("Evaluation runs")}>
          <header className="mb-3 flex items-center gap-2">
            <h2 className="font-semibold">{t("Evaluation runs")}</h2><Badge>{runs.length}</Badge>
            {canManage && <Button className="ml-auto" disabled={!ready.length} onClick={() => setForm({ mode: "run" })}>
              <Plus />{t("New evaluation")}
            </Button>}
          </header>
          {!runs.length && <Empty className="gap-2">
            <EmptyMedia variant="icon"><BarChart3 /></EmptyMedia><EmptyTitle>{t("No evaluation runs yet")}</EmptyTitle>
            {canManage && <EmptyDescription>{t("Select a completed benchmark to start an evaluation.")}</EmptyDescription>}
          </Empty>}
          <ul className="divide-y divide-border">
            {runs.map(run => {
              const name = run.name || run.run_id
              const dataset = byId.get(run.dataset_id)
              return <li key={run.run_id} className="flex flex-wrap items-center gap-x-6 gap-y-2 py-3">
                <div className="min-w-40 flex-1">
                  <div className="flex items-center gap-2">
                    <Button variant="link" size="sm" className="min-w-0 shrink px-0 text-sm font-medium" disabled={!dataset}
                      onClick={() => setDetail({ datasetId: run.dataset_id, runId: run.run_id })}>
                      <span className="truncate" title={name}>{name}</span>
                    </Button>
                    <Status status={run.status} cancelling={run.cancel_requested} />
                  </div>
                  <p className="mt-1 truncate text-xs text-muted-foreground">{dataset?.name ?? run.dataset_id} · {formatDateTime(run.created_at)}</p>
                  {run.error && <p className="mt-1 text-xs wrap-anywhere text-destructive">{run.error}</p>}
                </div>
                <dl className="flex gap-6 text-xs tabular-nums [&_dd]:mt-1 [&_dd]:font-medium [&_dt]:text-muted-foreground">
                  <div><dt>{t("Progress")}</dt><dd>{run.completed} / {run.total}
                    {!!run.failed && <span className="ml-2 text-destructive">{t("{{count}} failed", { count: run.failed })}</span>}
                  </dd></div>
                  <div><dt>Recall@10</dt><dd>{score(run.report?.metrics["recall@10"])}</dd></div>
                  <div><dt>{t("Overall score")}</dt><dd>{score(run.report?.overall_score)}</dd></div>
                </dl>
                {canManage && (isActive(run.status)
                  ? <Button variant="ghost" size="sm" disabled={busy || run.cancel_requested}
                    onClick={() => ask({ kind: "cancel", id: run.run_id, name })}>{t("Cancel task")}</Button>
                  : <Button size="icon-sm" variant="ghost" className="text-destructive" disabled={busy}
                    aria-label={t("Delete run {{name}}", { name })} title={t("Delete run")}
                    onClick={() => ask({ kind: "run", id: run.run_id, name })}><Trash2 /></Button>)}
              </li>
            })}
          </ul>
        </section>
      </div>}
    {lists && canManage && form && <EvaluationForms kbId={kbId} mode={form.mode} datasets={ready} initialDatasetId={form.datasetId}
      onClose={() => setForm(undefined)} onSuccess={() => { setForm(undefined); refresh() }} />}
    {lists && canManage && confirm && <Dialog open onOpenChange={open => { if (!open && !busy) setConfirm(undefined) }}>
      <DialogContent showCloseButton={!busy}>
        <DialogHeader>
          <DialogTitle>{action}</DialogTitle>
          <DialogDescription className="wrap-anywhere">{confirm.kind === "cancel"
            ? t("Stop “{{name}}”? Saved results will be kept.", { name: confirm.name })
            : t("Permanently delete “{{name}}”? This cannot be undone.", { name: confirm.name })}</DialogDescription>
        </DialogHeader>
        {actionError && <p role="alert" className="text-destructive">{actionError}</p>}
        <DialogFooter>
          <Button variant="outline" disabled={busy} onClick={() => setConfirm(undefined)}>{t("Back")}</Button>
          <Button variant="destructive" disabled={busy} onClick={handleConfirm}>{busy && <Spinner />}{action}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>}
  </div>
}
