import { useEffect, useState } from "react"
import { Link, useNavigate, useParams, useSearchParams } from "react-router"
import { BookOpen, ClipboardList, Copy, Files, MessagesSquare, Network, Rows3, Search, Settings, ChartNoAxesCombined } from "lucide-react"

import { getEvaluationAccess, type EvaluationAccess } from "@/api/knowledge-evaluation"
import { EvaluationWorkspace } from "./components/evaluation/EvaluationWorkspace"
import { getKnowledgeBase } from "@/api/knowledge"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useTranslation } from "@/i18n"
import type { KnowledgeBase } from "@/api/knowledge"
import { toast } from "sonner"
import { KnowledgeMcpButton } from "./components/KnowledgeMcpDialog"
import { KnowledgeSettingsDialog } from "./components/KnowledgeSettingsDialog"
import { KnowledgeTasksPanel } from "./components/KnowledgeTasksPanel"
import { KnowledgeEvaluationPanel } from "./components/KnowledgeEvaluationPanel"
import { ChatPanel } from "@/pages/knowledge/components/ChatPanel"
import { ChunksPanel } from "@/pages/knowledge/components/ChunksPanel"
import { FilesPanel } from "@/pages/knowledge/components/FilesPanel"
import { GraphPanel } from "@/pages/knowledge/components/GraphPanel"
import { SearchPanel } from "@/pages/knowledge/components/SearchPanel"

export default function KnowledgeBaseDetailPage() {
  const { kbId } = useParams<{ kbId: string }>()
  const [params] = useSearchParams()
  const evaluationOnly = params.get("tab") === "evaluation"
  const [evaluation, setEvaluation] = useState<EvaluationAccess | null>(null)
  const navigate = useNavigate()
  const { t } = useTranslation()
  const [base, setBase] = useState<KnowledgeBase | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [reload, setReload] = useState(0)
  const [settingsVersion, setSettingsVersion] = useState(0)
  const [activeTab, setActiveTab] = useState("documents")
  const [settingsOpen, setSettingsOpen] = useState(false)

  useEffect(() => {
    let active = true
    if (!kbId) return
    setLoading(true)
    setError("")
    // Shared administrators can open evaluation links without loading the owner's personal workspace.
    const request = evaluationOnly
      ? getEvaluationAccess(kbId).then(result => { if (active) setEvaluation(result) })
      : getKnowledgeBase(kbId).then(result => { if (active) setBase(result) })
    request
      .catch((caught: unknown) => { if (active) setError(caught instanceof Error ? caught.message : t("Request failed")) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [kbId, t, reload, evaluationOnly])

  const current = evaluationOnly ? evaluation : base
  if (kbId && (loading || (current && current.kb_id !== kbId && !error))) return <div className="grid h-full place-items-center text-muted-foreground" role="status" aria-label={t("Loading knowledge bases")}><Spinner className="size-6" /></div>
  if (!kbId || error || !current) return (
    <div className="grid h-full place-content-center justify-items-center gap-4 text-sm text-muted-foreground">
      <BookOpen className="size-8" strokeWidth={1.5} />
      <p role="alert">{error || t("Knowledge base not found")}</p>
      {kbId && <Button variant="outline" onClick={() => setReload((value) => value + 1)}>{t("Retry")}</Button>}
      <Link to="/knowledge" className="text-primary underline underline-offset-4">{t("Back to knowledge bases")}</Link>
    </div>
  )

  if (evaluationOnly && evaluation) return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex h-12 shrink-0 items-center gap-2 border-b border-border bg-card px-4 text-sm">
        <Link to="/knowledge" className="shrink-0 text-muted-foreground hover:text-foreground">{t("Knowledge Bases")}</Link>
        <span aria-hidden="true">/</span>
        <h1 className="truncate font-medium">{evaluation.name} · {t("Evaluation")}</h1>
      </header>
      <div className="min-h-0 flex-1">
        <EvaluationWorkspace key={kbId} kbId={kbId} active canManage={evaluation.permission === "manage"} supportsDocuments={evaluation.supports_documents} />
      </div>
    </div>
  )
  if (!base) return null

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-background text-foreground">
      <Tabs value={activeTab} onValueChange={(value) => setActiveTab(String(value))} key={kbId} className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        <header className="flex h-12 shrink-0 items-center justify-between gap-4 border-b border-border bg-card px-4">
          <div className="flex min-w-28 flex-1 items-center">
            <nav aria-label={t("Knowledge base navigation")} className="flex min-w-0 items-center gap-2 text-sm font-medium">
              <Link to="/knowledge" className="shrink-0 text-muted-foreground transition-colors hover:text-foreground">
                {t("Knowledge Bases")}
              </Link>
              <span aria-hidden="true" className="text-muted-foreground/40">/</span>
              <h1 className="truncate text-sm font-medium text-foreground">{base.name}</h1>
            </nav>
          </div>
          <TabsList className="min-w-0 shrink justify-start gap-1 overflow-x-auto">
            {([
              ["documents", Files, t("Documents")],
              ["chunks", Rows3, t("Chunks")],
              ["search", Search, t("Search")],
              ["graph", Network, t("Knowledge Graph")],
              ["chat", MessagesSquare, t("Knowledge Chat")],
              ["evaluation", ChartNoAxesCombined, t("Evaluation")],
              ["tasks", ClipboardList, t("Tasks")],
            ] as const).map(([value, Icon, label]) => (
              <TabsTrigger key={value} value={value}
                className="h-8 shrink-0 rounded-lg px-3 text-xs font-medium hover:bg-accent data-active:bg-selection data-active:text-selection-foreground">
                <Icon className="size-3.5" />{label}
              </TabsTrigger>
            ))}
          </TabsList>
          <div className="flex min-w-26 flex-1 justify-end gap-1">
            <KnowledgeMcpButton kbId={kbId} name={base.name} />
            <Button size="icon-sm" variant="ghost" aria-label={t("Copy ID")} title={t("Copy ID")} onClick={() => { void navigator.clipboard.writeText(kbId).then(() => toast.success(t("Collection ID copied"))).catch(() => toast.error(t("Unable to copy collection ID"))) }}><Copy /></Button>
            <Button size="icon-sm" variant="ghost" aria-label={t("Configure knowledge base")} title={t("Configure knowledge base")} onClick={() => setSettingsOpen(true)}><Settings /></Button>
          </div>
        </header>
        <TabsContent value="documents" className="min-h-0 flex-1"><FilesPanel kbId={kbId} settingsVersion={settingsVersion} /></TabsContent>
        <TabsContent value="chunks" className="min-h-0 flex-1"><ChunksPanel kbId={kbId} /></TabsContent>
        <TabsContent value="search" keepMounted className="min-h-0 flex-1"><SearchPanel kbId={kbId} settingsVersion={settingsVersion} /></TabsContent>
        <TabsContent value="graph" className="min-h-0 flex-1"><GraphPanel kbId={kbId} /></TabsContent>
        <TabsContent value="chat" keepMounted className="min-h-0 flex-1"><ChatPanel kbId={kbId} /></TabsContent>
        <TabsContent value="evaluation" keepMounted className="min-h-0 flex-1"><KnowledgeEvaluationPanel kbId={kbId} active={activeTab === "evaluation"} /></TabsContent>
        <TabsContent value="tasks" className="min-h-0 flex-1"><KnowledgeTasksPanel kbId={kbId} /></TabsContent>
      </Tabs>
      <KnowledgeSettingsDialog
        kbId={kbId}
        open={settingsOpen}
        onOpenChange={setSettingsOpen}
        onSaved={(updated) => {
          if (updated) {
            setBase({
              kb_id: updated.kb_id,
              name: updated.name,
              description: updated.description,
              status: updated.status
            })
          } else {
            void getKnowledgeBase(kbId).then(setBase).catch(() => {})
          }
          setSettingsVersion(value => value + 1)
        }}
        onDeleted={() => navigate("/knowledge", { replace: true })}
      />
    </div>
  )
}
