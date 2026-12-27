import { useEffect, useState } from "react"
import { toast } from "sonner"

import { ApiError } from "@/api/client"
import { startKnowledgeEvaluation, type KnowledgeEvaluationInput } from "@/api/knowledge"
import { getEvaluationAccess, type EvaluationAccess } from "@/api/knowledge-evaluation"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Spinner } from "@/components/ui/spinner"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import { EvaluationWorkspace } from "./evaluation/EvaluationWorkspace"
import { KnowledgeTasksPanel } from "./KnowledgeTasksPanel"

export function KnowledgeEvaluationPanel({ kbId, active = true }: { kbId: string; active?: boolean }) {
  const { t } = useTranslation()
  const [access, setAccess] = useState<EvaluationAccess | null>()
  const [error, setError] = useState("")
  const [retry, setRetry] = useState(0)
  const [tab, setTab] = useState("benchmarks")
  const [visitedQuick, setVisitedQuick] = useState(false)

  useEffect(() => {
    if (!active) return
    let current = true
    getEvaluationAccess(kbId).then(result => {
      if (current) { setAccess(result); setError("") }
    }).catch((caught: unknown) => {
      if (!current) return
      setAccess(null)
      setError(caught instanceof ApiError && caught.status === 403
        ? "" : caught instanceof Error ? caught.message : t("Request failed"))
    })
    return () => { current = false }
  }, [kbId, active, retry, t])

  if (access === undefined) return <div role="status" className="grid h-full place-items-center"><Spinner /></div>
  if (!access) return <div className="flex h-full min-h-0 flex-col">
    {error && <div className="flex items-center gap-3 px-(--page-padding) pt-3 text-sm text-destructive" role="alert">
      {error}<Button size="sm" variant="outline" onClick={() => setRetry(value => value + 1)}>{t("Retry")}</Button>
    </div>}
    <RetrievalEvaluation kbId={kbId} />
  </div>

  const canManage = access.permission === "manage"
  const canUsePersonal = canManage && access.supports_documents
  return <Tabs value={canUsePersonal ? tab : "benchmarks"} onValueChange={value => {
    if (value === "quick") setVisitedQuick(true)
    setTab(String(value))
  }} className="h-full min-h-0">
    {canUsePersonal && <TabsList className="shrink-0 gap-5 px-(--page-padding) pt-4">
      <TabsTrigger value="benchmarks">{t("Benchmarks and runs")}</TabsTrigger>
      <TabsTrigger value="quick">{t("Retrieval evaluation")}</TabsTrigger>
    </TabsList>}
    <TabsContent value="benchmarks" keepMounted className="min-h-0">
      <EvaluationWorkspace kbId={kbId} canManage={canManage} supportsDocuments={access.supports_documents}
        active={active && (!canUsePersonal || tab === "benchmarks")} />
    </TabsContent>
    {canUsePersonal && <TabsContent value="quick" keepMounted className="min-h-0">
      {visitedQuick && <RetrievalEvaluation kbId={kbId} />}
    </TabsContent>}
  </Tabs>
}

function RetrievalEvaluation({ kbId }: { kbId: string }) {
  const { t } = useTranslation()
  const [dataset, setDataset] = useState<KnowledgeEvaluationInput | null>(null)
  const [text, setText] = useState("")
  const [error, setError] = useState("")
  const [busy, setBusy] = useState(false)
  const [version, setVersion] = useState(0)
  async function start(event: React.FormEvent) {
    event.preventDefault()
    if (busy) return
    setError(""); setBusy(true)
    try {
      const payload: KnowledgeEvaluationInput = text.trim() ? JSON.parse(text) : dataset
      if (!payload) throw new Error(t("Please upload or paste an evaluation dataset"))
      await startKnowledgeEvaluation(kbId, payload)
      toast.success(t("Evaluation task submitted"))
      setVersion(v => v + 1)
    } catch (e) { setError(e instanceof Error ? e.message : t("Failed to submit evaluation")) }
    finally { setBusy(false) }
  }
  return <div className="flex h-full min-h-0 flex-col overflow-auto">
    <form className="grid gap-4 border-b border-border p-(--page-padding)" onSubmit={start}>
      <div className="flex items-center justify-between"><h2 className="text-sm font-semibold">{t("Retrieval evaluation")}</h2><Button type="submit" disabled={busy || (!dataset && !text.trim())}>{busy ? t("Submitting…") : t("Run evaluation")}</Button></div>
      <p className="text-sm text-muted-foreground">{t("Import an evaluation dataset with queries and relevant chunk IDs to measure retrieval quality using this collection's current settings.")}</p>
      <Label className="grid gap-2 text-sm">{t("Evaluation dataset JSON")}<Input type="file" accept=".json,application/json" onChange={async e => {
        const input = e.currentTarget
        const file = input.files?.[0]
        input.value = ""
        if (!file) return
        setDataset(null); setError("")
        try { const parsed = JSON.parse(await file.text()) as KnowledgeEvaluationInput; setDataset(parsed); setText("") }
        catch (caught) { setError(caught instanceof Error ? caught.message : t("File is not valid JSON")) }
      }} /></Label>
      {dataset && <p className="text-xs text-muted-foreground">{dataset.dataset_id} · {t("{{count}} queries", { count: dataset.samples?.length ?? 0 })}</p>}
      <Textarea aria-label={t("Paste evaluation dataset JSON")} value={text} rows={5} onChange={e => setText(e.target.value)} placeholder={'{"dataset_id":"eval-sample", "dataset_version":"1", "corpus_version":"1", "ks":[3,5,8], "samples":[{"query_id":"q1", "query":"Sample question", "split":"validation", "relevant_chunk_ids":["file-id:0"]}]}'} />
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </form>
    <KnowledgeTasksPanel kbId={kbId} evaluationsOnly embedded version={version} />
  </div>
}
