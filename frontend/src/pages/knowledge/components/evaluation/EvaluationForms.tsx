import { useEffect, useId, useState } from "react"
import { toast } from "sonner"

import {
  generateEvaluationDataset,
  getEvaluationGraphStatus,
  startEvaluationRun,
  uploadEvaluationDataset,
  type EvaluationDataset,
} from "@/api/knowledge-evaluation"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { useOptionalModel } from "@/context/ModelContext"
import { useTranslation } from "@/i18n"

interface Props {
  kbId: string
  mode: "upload" | "generate" | "run"
  datasets: EvaluationDataset[]
  initialDatasetId?: string
  onClose: () => void
  onSuccess: () => void
}

function ModelField({ label, models, value, onChange, optional = false }: {
  label: string
  models: string[]
  value: string
  onChange: (value: string) => void
  optional?: boolean
}) {
  const { t } = useTranslation()
  const id = useId()
  return (
    <div className="grid min-w-0 gap-2">
      <Label htmlFor={id}>{label}</Label>
      <Select value={value || null} onValueChange={next => onChange(next ?? "")} disabled={!models.length}>
        <SelectTrigger id={id} className="w-full">
          <SelectValue className="truncate" placeholder={optional ? t("None") : t("Select an enabled model")} />
        </SelectTrigger>
        <SelectContent className="max-w-[90vw]">
          {optional && <SelectItem value="">{t("None")}</SelectItem>}
          {models.map(model => <SelectItem key={model} value={model}>{model}</SelectItem>)}
        </SelectContent>
      </Select>
    </div>
  )
}

async function checkQuestions(file: File) {
  const lines = (await file.text()).split(/\r?\n/)
  let count = 0
  for (const [index, line] of lines.entries()) {
    if (!line.trim()) continue
    try {
      const item = JSON.parse(line)
      if (typeof item?.query !== "string" || !item.query.trim()) return { invalid: index + 1 }
    } catch {
      return { invalid: index + 1 }
    }
    count++
  }
  return { count }
}

export function EvaluationForms({ kbId, mode, datasets, initialDatasetId, onClose, onSuccess }: Props) {
  const { t } = useTranslation()
  const catalog = useOptionalModel()
  const models = catalog?.models.filter(model => model.is_available).map(model => model.id) ?? []
  const [name, setName] = useState(() => mode === "run" ? `eval-${new Date().toISOString().slice(0, 19).replace(/[-:]/g, "")}` : "")
  const [description, setDescription] = useState("")
  const [file, setFile] = useState<File>()
  const [graphStatus, setGraphStatus] = useState<"loading" | "ready" | "empty" | "error">("loading")
  const [graphRetry, setGraphRetry] = useState(0)
  const [useGraph, setUseGraph] = useState(false)
  const [generator, setGenerator] = useState("")
  const [datasetId, setDatasetId] = useState(initialDatasetId || datasets[0]?.dataset_id)
  const [answer, setAnswer] = useState("")
  const [judge, setJudge] = useState("")
  const [error, setError] = useState("")
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (mode !== "generate") return
    let active = true
    getEvaluationGraphStatus(kbId)
      .then(status => { if (active) setGraphStatus(status.indexed_chunks > 0 ? "ready" : "empty") })
      .catch(() => { if (active) setGraphStatus("error") })
    return () => { active = false }
  }, [kbId, mode, graphRetry])

  const dataset = datasets.find(item => item.dataset_id === datasetId)
  const showModels = mode === "generate" || (mode === "run" && dataset?.has_gold_answers)
  const hasAnswers = !!dataset?.has_gold_answers
  const incompletePair = hasAnswers && !!answer !== !!judge
  const canSubmit = !busy && !!name.trim() && (
    mode === "upload" ? !!file
    : mode === "generate" ? models.includes(generator) && (!useGraph || graphStatus === "ready")
    : !!dataset && !incompletePair && (!hasAnswers || !answer || (models.includes(answer) && models.includes(judge)))
  )

  function handleFileChange(selected?: File) {
    setError("")
    setFile(undefined)
    if (!selected) return
    if (!selected.name.toLowerCase().endsWith(".jsonl") || selected.size > 10 * 1024 * 1024 || !selected.size) {
      setError(t("Choose a non-empty JSONL file up to 10 MiB."))
      return
    }
    setFile(selected)
    if (!name) setName(selected.name.slice(0, -6).slice(0, 255))
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSubmit) return
    setBusy(true)
    setError("")
    try {
      if (mode === "upload" && file) {
        const { invalid, count } = await checkQuestions(file)
        if (invalid) throw new Error(t("Line {{line}} must contain a JSON object with a query.", { line: invalid }))
        if (!count) throw new Error(t("Choose a non-empty JSONL file up to 10 MiB."))
        await uploadEvaluationDataset(kbId, file, name.trim(), description.trim())
        toast.success(t("Benchmark uploaded"))
      } else if (mode === "generate") {
        const fields = new FormData(event.currentTarget)
        await generateEvaluationDataset(kbId, {
          name: name.trim(),
          description: description.trim(),
          llm_model_spec: generator,
          generation_mode: useGraph ? "graph_enhanced" : "vector",
          count: Number(fields.get("count")),
          neighbors_count: Number(fields.get("neighbors_count")),
          concurrency_count: Number(fields.get("concurrency_count")),
          graph_expand_top_k: useGraph ? Number(fields.get("graph_expand_top_k")) : 1,
        })
        toast.success(t("Benchmark generation started"))
      } else if (mode === "run" && dataset) {
        await startEvaluationRun(kbId, {
          dataset_id: dataset.dataset_id,
          name: name.trim(),
          model_config: hasAnswers && answer && judge ? { answer_llm: answer, judge_llm: judge } : {},
        })
        toast.success(t("Evaluation task submitted"))
      }
      onSuccess()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("Request failed"))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={open => { if (!busy && !open) onClose() }}>
      <DialogContent showCloseButton={!busy} className="max-h-[90dvh] w-[calc(100%-2rem)] overflow-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>{mode === "upload" ? t("Upload benchmark") : mode === "generate" ? t("Generate benchmark") : t("New evaluation")}</DialogTitle>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="grid min-w-0 gap-4">
          <fieldset disabled={busy} className="grid min-w-0 gap-4">
            <Label className="grid gap-2">
              {mode === "run" ? t("Evaluation name") : t("Benchmark name")}
              <Input required maxLength={mode === "upload" ? 255 : 100} value={name} onChange={event => setName(event.target.value)} />
            </Label>
            {mode !== "run" && (
              <Label className="grid gap-2">{t("Description (optional)")}
                <Textarea rows={2} value={description} onChange={event => setDescription(event.target.value)} />
              </Label>
            )}
            {mode === "upload" && (
              <div className="grid min-w-0 gap-2">
                <Label className="grid gap-2">{t("JSONL file")}
                  <Input type="file" accept=".jsonl" onChange={event => handleFileChange(event.target.files?.[0])} />
                </Label>
                <p className="text-xs leading-5 text-muted-foreground">{t("One question per line, up to 10 MiB. Reference chunk IDs and answers are optional.")}</p>
                <code className="rounded-md bg-muted p-3 text-xs break-all text-muted-foreground">
                  {'{"query":"Sample question","gold_chunk_ids":["file-id:0"],"gold_answer":"Sample answer"}'}
                </code>
              </div>
            )}
            {mode === "generate" && (
              <>
                <ModelField label={t("Question generation model")} models={models} value={generator} onChange={setGenerator} />
                <div className="grid grid-cols-2 gap-4">
                  <Label className="grid gap-2">{t("Questions")}<Input type="number" required name="count" defaultValue={10} min={1} max={100} /></Label>
                  <Label className="grid gap-2">{t("Neighboring chunks")}<Input type="number" required name="neighbors_count" defaultValue={1} min={0} max={10} /></Label>
                  <Label className="grid gap-2">{t("Concurrency")}<Input type="number" required name="concurrency_count" defaultValue={10} min={1} max={20} /></Label>
                  {useGraph && <Label className="grid gap-2">{t("Graph expansion limit")}<Input type="number" required name="graph_expand_top_k" defaultValue={1} min={1} max={3} /></Label>}
                </div>
                <div className="grid gap-2">
                  <Label>
                    <Checkbox checked={useGraph} disabled={busy || graphStatus !== "ready"} onCheckedChange={checked => setUseGraph(checked === true)} />
                    {t("Use graph-enhanced generation")}
                    {graphStatus === "loading" && <Spinner aria-label={t("Loading knowledge graph")} />}
                  </Label>
                  {graphStatus === "empty" && <p className="text-xs text-muted-foreground">{t("Graph enhancement requires indexed graph chunks.")}</p>}
                  {graphStatus === "error" && <div className="flex items-center gap-2 text-xs text-muted-foreground">
                    {t("Knowledge Graph")} · {t("Request failed")}
                    <Button type="button" size="sm" variant="ghost" onClick={() => {
                      setGraphStatus("loading")
                      setGraphRetry(value => value + 1)
                    }}>{t("Retry")}</Button>
                  </div>}
                </div>
              </>
            )}
            {mode === "run" && (
              <>
                <div className="grid min-w-0 gap-2">
                  <Label htmlFor="evaluation-benchmark">{t("Benchmark")}</Label>
                  <Select value={dataset?.dataset_id || null} onValueChange={value => {
                    setDatasetId(value ?? "")
                    setAnswer("")
                    setJudge("")
                    setError("")
                  }}>
                    <SelectTrigger id="evaluation-benchmark" className="w-full">
                      <SelectValue className="truncate" placeholder={t("Select a benchmark")}>{dataset && `${dataset.name} (${dataset.count})`}</SelectValue>
                    </SelectTrigger>
                    <SelectContent className="max-w-[90vw]">
                      {datasets.map(item => <SelectItem key={item.dataset_id} value={item.dataset_id}>{item.name} ({item.count})</SelectItem>)}
                    </SelectContent>
                  </Select>
                </div>
                {hasAnswers && (
                  <div className="grid gap-4 sm:grid-cols-2">
                    <ModelField optional label={t("Answer model")} models={models} value={answer} onChange={setAnswer} />
                    <ModelField optional label={t("Judge model")} models={models} value={judge} onChange={setJudge} />
                  </div>
                )}
                {dataset && <p role="status" className={incompletePair ? "text-xs text-destructive" : "text-xs text-muted-foreground"}>
                  {incompletePair ? t("Select both models or clear both.")
                    : hasAnswers && answer ? t("The selected models will generate and judge answers.")
                    : hasAnswers ? t("Choose both models to score answers, or leave both empty for retrieval only.")
                    : dataset.has_gold_chunks ? t("Retrieval evaluation only. No models are needed.")
                    : t("This benchmark has no reference labels. Only retrieval results will be shown.")}
                </p>}
              </>
            )}
            {showModels && !models.length && (
              <div className="flex items-center gap-2 text-xs text-muted-foreground">
                {catalog?.loading ? t("Loading") : t("No enabled chat models")}
                {catalog && !catalog.loading && <Button type="button" variant="ghost" size="sm" onClick={catalog.refreshModels}>{t("Retry")}</Button>}
              </div>
            )}
          </fieldset>
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>{t("Cancel")}</Button>
            <Button type="submit" disabled={!canSubmit}>
              {busy && <Spinner />}
              {mode === "upload" ? t("Upload") : mode === "generate" ? t("Generate") : t("Run evaluation")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
