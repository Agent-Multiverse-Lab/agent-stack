import { useEffect, useId, useState } from "react"
import { ArrowLeft, ChevronDown, Download, WrapText } from "lucide-react"
import { toast } from "sonner"

import { downloadEvaluationDataset, getEvaluationDataset, getEvaluationRun } from "@/api/knowledge-evaluation"
import type {
  EvaluationDataset, EvaluationQuestion, EvaluationResult, EvaluationResultFilter, EvaluationRun
} from "@/api/knowledge-evaluation"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useTranslation } from "@/i18n"
import { formatDateTime } from "@/pages/knowledge/lib/format"
import { isReady } from "./benchmark"

interface DetailProps {
  kbId: string
  dataset: EvaluationDataset
  runs: EvaluationRun[]
  initialRunId?: string
  onBack: () => void
}

export function EvaluationDetail({ kbId, dataset, runs, initialRunId, onBack }: DetailProps) {
  const { t } = useTranslation()
  const [selected, setSelected] = useState(initialRunId ?? runs[0]?.run_id)
  const [downloading, setDownloading] = useState(false)
  const run = runs.find(item => item.run_id === selected) ?? runs[0]
  const ready = isReady(dataset)

  async function handleDownload() {
    setDownloading(true)
    try { await downloadEvaluationDataset(dataset) }
    catch (error) { toast.error(error instanceof Error ? error.message : t("Request failed")) }
    finally { setDownloading(false) }
  }

  return <section className="min-h-0 flex-1 overflow-auto p-(--page-padding) text-sm">
    <header className="mb-4 flex flex-wrap items-center gap-3">
      <Button size="sm" variant="ghost" onClick={onBack}><ArrowLeft />{t("Back to list")}</Button>
      <div className="min-w-40 flex-1">
        <h2 className="font-semibold wrap-anywhere">{dataset.name}</h2>
        {dataset.description && <p className="mt-1 text-xs wrap-anywhere text-muted-foreground">{dataset.description}</p>}
      </div>
      <Button variant="outline" disabled={downloading || !ready} onClick={handleDownload}>
        {downloading ? <Spinner /> : <Download />}{t("Download")}
      </Button>
    </header>
    <Tabs defaultValue={initialRunId ? "results" : "questions"}>
      <TabsList className="mb-4 gap-5">
        <TabsTrigger value="questions">{t("Questions")}<Badge>{dataset.count}</Badge></TabsTrigger>
        <TabsTrigger value="results">{t("Evaluation results")}<Badge>{runs.length}</Badge></TabsTrigger>
      </TabsList>
      <TabsContent value="questions">
        <EvaluationPage key={dataset.dataset_id} kbId={kbId} dataset={dataset} />
      </TabsContent>
      <TabsContent value="results">
        {run ? <>
          <div className="mb-3 flex flex-wrap items-center gap-3">
            <Select value={run.run_id} onValueChange={value => { if (value) setSelected(value) }}>
              <SelectTrigger aria-label={t("Evaluation run")} className="max-w-full sm:max-w-96">
                <SelectValue className="truncate">{run.name || run.run_id}</SelectValue>
              </SelectTrigger>
              <SelectContent>
                {runs.map(item => <SelectItem key={item.run_id} value={item.run_id}>
                  <span className="block max-w-80 truncate">{item.name || item.run_id} · {formatDateTime(item.created_at)}</span>
                </SelectItem>)}
              </SelectContent>
            </Select>
            <Badge variant={run.status === "failed" ? "destructive" : "secondary"}>
              {{ pending: t("Pending"), running: t("Running"), failed: t("Failed"), completed: t("Completed"), cancelled: t("Cancelled") }[run.status]}
            </Badge>
            <span className="text-xs text-muted-foreground">{formatDateTime(run.created_at)}</span>
            <span className="tabular-nums">{run.completed} / {run.total} · {t("{{count}} failed", { count: run.failed })}</span>
          </div>
          {run.error && <p className="mb-3 wrap-anywhere text-destructive" role="alert">{run.error}</p>}
          {run.model_config.answer_llm && <p className="mb-3 text-xs wrap-anywhere text-muted-foreground">
            {t("Answer model")} · {run.model_config.answer_llm} · {t("Judge model")} · {run.model_config.judge_llm}
          </p>}
          {run.report && <div className="mb-4 flex flex-wrap gap-x-5 gap-y-2 rounded-md bg-muted px-4 py-3">
            <Metric label={t("Overall score")} value={run.report.overall_score} />
            {Object.entries(run.report.metrics).map(([key, value]) => key !== "overall_score" &&
              <Metric key={key} label={key === "answer_correctness" ? t("Answer accuracy") : key} value={value} />)}
          </div>}
          <EvaluationPage key={run.run_id} kbId={kbId} dataset={dataset} run={run} />
        </> : <p className="py-10 text-center text-muted-foreground">{t("No evaluation runs yet")}</p>}
      </TabsContent>
    </Tabs>
  </section>
}

function Metric({ label, value }: { label: string; value?: number | null }) {
  return <span className="flex flex-col gap-1">
    <span className="text-xs text-muted-foreground">{label}</span>
    <strong className="font-medium tabular-nums">{typeof value === "number" ? `${(value * 100).toFixed(1)}%` : "—"}</strong>
  </span>
}

type Row = EvaluationQuestion | EvaluationResult

function matches(row: Row, term: string, annotation: string) {
  if ("success" in row) {
    const fields = row.success
      ? [row.detail.query_text, row.detail.gold_answer, row.detail.generated_answer, row.answer_scores.reasoning]
      : [row.query, row.error]
    return fields.some(field => typeof field === "string" && field.toLowerCase().includes(term))
  }
  if (annotation === "chunks" && !row.gold_chunk_ids.length) return false
  if (annotation === "answer" && !row.gold_answer) return false
  if (annotation === "query" && (row.gold_chunk_ids.length || row.gold_answer)) return false
  return [row.query, row.gold_answer, ...row.gold_chunk_ids].some(field => field?.toLowerCase().includes(term))
}

function EvaluationPage({ kbId, dataset, run }: Pick<DetailProps, "kbId" | "dataset"> & { run?: EvaluationRun }) {
  const { t } = useTranslation()
  const [page, setPage] = useState(1)
  const [size, setSize] = useState(20)
  const [keyword, setKeyword] = useState("")
  const [wrap, setWrap] = useState(true)
  const [annotation, setAnnotation] = useState("all")
  const [filter, setFilter] = useState<EvaluationResultFilter | undefined>()
  const [data, setData] = useState<{ rows: Row[]; total: number }>()
  const [error, setError] = useState("")
  const [retry, setRetry] = useState(0)
  const runId = run?.run_id
  const datasetId = dataset.dataset_id
  const progress = run?.completed ?? dataset.count
  const status = run?.status ?? dataset.generation_status

  useEffect(() => {
    let active = true
    setError("")
    const request = runId
      ? getEvaluationRun(kbId, runId, page, size, filter).then(result => ({ rows: result.results, total: result.filtered }))
      : getEvaluationDataset(kbId, datasetId, page, size).then(result => ({ rows: result.items, total: result.count }))
    request.then(result => { if (active) setData(result) })
      .catch(caught => { if (active) setError(caught instanceof Error ? caught.message : t("Request failed")) })
    return () => { active = false }
  }, [kbId, datasetId, runId, page, size, filter, progress, status, retry, t])

  function handlePage(next: number) {
    setPage(next)
    setData(undefined)
  }

  const term = keyword.trim().toLowerCase()
  const rows = data?.rows.map((row, index) => ({ row, index })).filter(({ row }) => matches(row, term, annotation))
  const resultFilters = {
    all: t("All results"), success: t("Successful queries"), failed: t("Failed queries"),
    answer_errors: t("Incorrect answers"), errors_or_low_recall: t("Incorrect or Recall@10 < 1")
  }
  const annotations = {
    all: t("All annotations"), answer: t("With reference answers"), chunks: t("With reference chunks"), query: t("Query only")
  }
  const search = t("Search this page")
  const pageCount = Math.max(1, Math.ceil((data?.total ?? 0) / size))
  const showAnswers = !!run && (dataset.has_gold_answers || !!run.model_config.answer_llm)
  return <>
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <Input type="search" aria-label={search} placeholder={search} value={keyword} onChange={event => setKeyword(event.target.value)} className="max-w-60" />
      {run ? <Select value={filter ?? "all"} items={resultFilters} onValueChange={value => {
        if (!value || value === (filter ?? "all")) return
        setFilter(value === "all" ? undefined : value as EvaluationResultFilter)
        handlePage(1)
      }}>
        <SelectTrigger aria-label={t("Filter results")}><SelectValue /></SelectTrigger>
        <SelectContent>{Object.entries(resultFilters).map(([key, label]) => <SelectItem key={key} value={key}>{label}</SelectItem>)}</SelectContent>
      </Select> : <Select value={annotation} items={annotations} onValueChange={value => setAnnotation(value ?? "all")}>
        <SelectTrigger aria-label={t("Filter annotations on this page")}><SelectValue /></SelectTrigger>
        <SelectContent>{Object.entries(annotations).map(([key, label]) => <SelectItem key={key} value={key}>{label}</SelectItem>)}</SelectContent>
      </Select>}
      <Button size="icon" variant={wrap ? "secondary" : "ghost"} aria-pressed={wrap} title={t("Wrap text")} aria-label={t("Wrap text")} onClick={() => setWrap(!wrap)}><WrapText /></Button>
    </div>
    {error && <p role="alert" className="my-3 flex items-center gap-2 text-destructive">
      {error}<Button variant="outline" size="sm" onClick={() => setRetry(value => value + 1)}>{t("Retry")}</Button>
    </p>}
    {!data ? !error && <Spinner className="mx-auto my-10" aria-label={t("Loading")} /> : <>
      <Table className={`table-fixed [&_td]:align-top ${showAnswers ? "min-w-240" : "min-w-140"} ${wrap ? "[&_td]:wrap-anywhere [&_td]:whitespace-pre-wrap" : "[&_td]:truncate"}`}>
        <TableHeader><TableRow>
          <TableHead className="w-16">#</TableHead>
          <TableHead>{t("Query")}</TableHead>
          {run ? <>
            {showAnswers && <TableHead>{t("Reference answer")}</TableHead>}
            {showAnswers && <TableHead>{t("Generated answer")}</TableHead>}
            <TableHead>{t("Retrieval metrics")}</TableHead>
            {showAnswers && <TableHead>{t("Answer judgment")}</TableHead>}
          </> : <>
            {dataset.has_gold_chunks && <TableHead>{t("Reference chunks")}</TableHead>}
            {dataset.has_gold_answers && <TableHead>{t("Reference answer")}</TableHead>}
          </>}
        </TableRow></TableHeader>
        <TableBody>
          {rows?.map(({ row, index }) => {
            const number = (page - 1) * size + index + 1
            if ("success" in row) return <ResultRow key={index} result={row} number={number} showAnswers={showAnswers} />
            return <TableRow key={index}>
              <TableCell className="text-muted-foreground tabular-nums">{number}</TableCell>
              <TableCell title={row.query}>{row.query}</TableCell>
              {dataset.has_gold_chunks && <TableCell className="font-mono text-xs">{row.gold_chunk_ids.join(", ") || "—"}</TableCell>}
              {dataset.has_gold_answers && <TableCell title={row.gold_answer ?? ""}>{row.gold_answer || "—"}</TableCell>}
            </TableRow>
          })}
        </TableBody>
      </Table>
      {!rows?.length && <p className="py-10 text-center text-muted-foreground">{t("No matching items on this page")}</p>}
      <footer className="mt-3 flex flex-wrap items-center justify-end gap-3 text-xs text-muted-foreground">
        <Select value={size} onValueChange={value => { if (value && value !== size) { setSize(value); handlePage(1) } }}>
          <SelectTrigger aria-label={t("Rows per page")}><SelectValue /></SelectTrigger>
          <SelectContent>{[20, 50, 100].map(n => <SelectItem key={n} value={n}>{n}</SelectItem>)}</SelectContent>
        </Select>
        <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => handlePage(page - 1)}>{t("Previous page")}</Button>
        <span className="tabular-nums">{t("Page {{page}} of {{count}}", { page, count: pageCount })}</span>
        <Button variant="outline" size="sm" disabled={page >= pageCount} onClick={() => handlePage(page + 1)}>{t("Next page")}</Button>
      </footer>
    </>}
  </>
}

function ResultRow({ result, number, showAnswers }: { result: EvaluationResult; number: number; showAnswers: boolean }) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(false)
  const panelId = useId()
  const index = <TableCell className="text-muted-foreground tabular-nums">{number}</TableCell>
  if (!result.success) return <TableRow>
    {index}
    <TableCell>{result.query}</TableCell>
    <TableCell colSpan={showAnswers ? 4 : 1} className="text-destructive">{result.error}</TableCell>
  </TableRow>
  const { detail, retrieval_scores: scores, answer_scores: answer } = result
  return <>
    <TableRow>
      {index}
      <TableCell title={detail.query_text}>
        {detail.query_text}
        {!!detail.gold_chunk_ids?.length && <p className="mt-2 text-xs text-muted-foreground">
          {t("Reference chunks")} · {detail.gold_chunk_ids.join(", ")}
        </p>}
        {!!detail.retrieved_chunks.length && <div className="mt-2">
          <Button size="xs" variant="outline" aria-expanded={expanded} aria-controls={expanded ? panelId : undefined} onClick={() => setExpanded(!expanded)}>
            <ChevronDown className={expanded ? "rotate-180" : ""} />{t("Retrieved chunks")} ({detail.retrieved_chunks.length})
          </Button>
        </div>}
      </TableCell>
      {showAnswers && <TableCell title={detail.gold_answer ?? ""}>{detail.gold_answer || "—"}</TableCell>}
      {showAnswers && <TableCell title={detail.generated_answer}>{detail.generated_answer || "—"}</TableCell>}
      <TableCell>
        {Object.keys(scores).length ? <div className="grid grid-cols-[repeat(auto-fit,minmax(4rem,1fr))] gap-2 text-xs">
          {Object.entries(scores).map(([key, value]) => <Metric key={key} label={key} value={value} />)}
        </div> : "—"}
      </TableCell>
      {showAnswers && <TableCell title={answer.reasoning}>
        {answer.score === undefined ? "—" : <Badge variant={answer.score > 0.5 ? "success" : "destructive"}>
          {answer.score > 0.5 ? t("Correct") : t("Incorrect")}
        </Badge>}
        {answer.reasoning && <p className="mt-2 text-xs text-muted-foreground">{String(answer.reasoning)}</p>}
      </TableCell>}
    </TableRow>
    {expanded && <TableRow id={panelId}>
      <TableCell colSpan={showAnswers ? 6 : 3} className="bg-muted/35">
        <div className="max-h-80 space-y-4 overflow-auto px-4 text-xs wrap-anywhere whitespace-pre-wrap">
          {detail.retrieved_chunks.map((chunk, rank) => {
            const id = chunk.chunk_id || chunk.metadata?.chunk_id
            return <div key={rank} className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-muted-foreground">#{rank + 1} {chunk.file_name || chunk.metadata?.source} {id}</span>
                {id && detail.gold_chunk_ids?.includes(id) && <Badge variant="success">{t("Matched")}</Badge>}
              </div>
              <p>{chunk.content}</p>
            </div>
          })}
        </div>
      </TableCell>
    </TableRow>}
  </>
}
