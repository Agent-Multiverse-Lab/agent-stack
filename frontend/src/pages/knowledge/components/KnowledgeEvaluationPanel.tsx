import { Label } from "@/components/ui/label"
import { useState } from "react"
import { toast } from "sonner"
import { startKnowledgeEvaluation } from "@/api/knowledge"
import type { KnowledgeEvaluationInput } from "@/api/knowledge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import { KnowledgeTasksPanel } from "./KnowledgeTasksPanel"

export function KnowledgeEvaluationPanel({ kbId }: { kbId: string }) {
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
