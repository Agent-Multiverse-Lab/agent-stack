import { apiClient } from "@/api/client"
import { saveKnowledgeDownload, type KnowledgeTask } from "@/api/knowledge"

type JobStatus = KnowledgeTask["status"]
export type EvaluationResultFilter = "success" | "failed" | "answer_errors" | "errors_or_low_recall"

export interface GenerateDatasetInput {
  name: string
  description: string
  count: number
  neighbors_count: number
  concurrency_count: number
  llm_model_spec: string
  generation_mode: "vector" | "graph_enhanced"
  graph_expand_top_k: number
}

export interface EvaluationRunInput {
  dataset_id: string
  name: string
  model_config: { answer_llm?: string; judge_llm?: string }
}

export interface EvaluationDataset {
  kb_id: string
  dataset_id: string
  name: string
  description: string
  count: number
  target_count: number
  has_gold_chunks: boolean
  has_gold_answers: boolean
  created_at: string
  generation_mode: GenerateDatasetInput["generation_mode"] | null
  generation_status: JobStatus | null
  generation_error: string | null
  generation_job_id: string | null
  cancel_requested: boolean
  can_resume: boolean
}

export interface EvaluationQuestion {
  query: string
  gold_chunk_ids: string[]
  gold_answer: string | null
}

export interface EvaluationRun {
  run_id: string
  dataset_id: string
  name: string | null
  status: JobStatus
  total: number
  completed: number
  failed: number
  cancel_requested: boolean
  model_config: EvaluationRunInput["model_config"]
  created_at: string
  started_at: string | null
  finished_at: string | null
  error: string | null
  report: { metrics: Record<string, number | null>; overall_score: number | null } | null
}

export type EvaluationResult =
  | { success: false; query: string; error: string }
  | {
      success: true
      detail: {
        query_text: string
        gold_chunk_ids: string[] | null
        gold_answer: string | null
        generated_answer: string
        retrieved_chunks: {
          chunk_id?: string
          file_name?: string
          content?: string
          score?: number | null
          metadata?: { chunk_id?: string; source?: string }
        }[]
        metrics: Record<string, number | string>
      }
      retrieval_scores: Record<string, number>
      answer_scores: { score?: number; reasoning?: string }
    }

interface JobReceipt {
  dataset_id: string
  job_id: string
  run_id: string | null
}

const auth = { requiresAuth: true }
const encode = encodeURIComponent
const basePath = (kbId: string) => `/api/knowledge/knowledge-bases/${encode(kbId)}`
const evaluationPath = (kbId: string) => `/api/evaluation/knowledge-bases/${encode(kbId)}`
const datasetPath = (datasetId: string) => `/api/evaluation/datasets/${encode(datasetId)}`

export interface EvaluationAccess {
  kb_id: string
  name: string
  permission: "read" | "manage"
  supports_documents: boolean
}

export const getEvaluationAccess = (kbId: string) =>
  apiClient.apiGet<EvaluationAccess>(basePath(kbId), auth)

export const getEvaluationGraphStatus = (kbId: string) =>
  apiClient.apiGet<{ indexed_chunks: number }>(`${basePath(kbId)}/graph-build/status`, auth)

export const listEvaluationDatasets = (kbId: string) =>
  apiClient.apiGet<EvaluationDataset[]>(`${evaluationPath(kbId)}/datasets`, auth)

export const getEvaluationDataset = (kbId: string, datasetId: string, page: number, pageSize: number) =>
  apiClient.apiGet<EvaluationDataset & { items: EvaluationQuestion[] }>(
    `${evaluationPath(kbId)}/datasets/${encode(datasetId)}?page=${page}&page_size=${pageSize}`, auth
  )

export function uploadEvaluationDataset(kbId: string, file: File, name: string, description: string) {
  const data = new FormData()
  data.set("file", file)
  data.set("name", name)
  data.set("description", description)
  return apiClient.apiPost<EvaluationDataset, FormData>(`${evaluationPath(kbId)}/datasets/upload`, data, auth)
}

export const generateEvaluationDataset = (kbId: string, payload: GenerateDatasetInput) =>
  apiClient.apiPost<JobReceipt, GenerateDatasetInput>(`${evaluationPath(kbId)}/datasets/generate`, payload, auth)

export const resumeEvaluationDataset = (kbId: string, datasetId: string) =>
  apiClient.apiPost<JobReceipt>(`${evaluationPath(kbId)}/datasets/${encode(datasetId)}/resume`, undefined, auth)

export async function downloadEvaluationDataset(dataset: EvaluationDataset) {
  const response = await apiClient.apiFetch(`${datasetPath(dataset.dataset_id)}/download`, auth)
  const name = dataset.name.replace(/[\\/:*?"<>|]/g, "_").replace(/\.jsonl$/i, "")
  saveKnowledgeDownload(await response.blob(), `${name || dataset.dataset_id}.jsonl`)
}

export const deleteEvaluationDataset = (datasetId: string) =>
  apiClient.apiDelete(datasetPath(datasetId), auth)

export const listEvaluationRuns = (kbId: string) =>
  apiClient.apiGet<EvaluationRun[]>(`${evaluationPath(kbId)}/runs`, auth)

export const startEvaluationRun = (kbId: string, payload: EvaluationRunInput) =>
  apiClient.apiPost<JobReceipt, EvaluationRunInput>(`${evaluationPath(kbId)}/runs`, payload, auth)

export function getEvaluationRun(kbId: string, runId: string, page: number, pageSize: number, filter?: EvaluationResultFilter) {
  const query = new URLSearchParams({ page: String(page), page_size: String(pageSize) })
  if (filter) query.set("result_filter", filter)
  return apiClient.apiGet<EvaluationRun & { results: EvaluationResult[]; filtered: number }>(
    `${evaluationPath(kbId)}/runs/${encode(runId)}?${query}`, auth
  )
}

export const deleteEvaluationRun = (kbId: string, runId: string) =>
  apiClient.apiDelete(`${evaluationPath(kbId)}/runs/${encode(runId)}`, auth)

export const cancelEvaluationJob = (kbId: string, jobId: string) =>
  apiClient.apiPost(`${basePath(kbId)}/jobs/${encode(jobId)}/cancel`, undefined, auth)
