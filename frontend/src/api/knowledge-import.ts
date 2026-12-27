import { apiClient } from "@/api/client"
import { catalogPath } from "@/api/knowledge-catalog"
import i18n from "@/i18n"

export type ImportSource =
  | { kind: "files"; files: File[] }
  | { kind: "url"; url: string }
  | { kind: "workspace"; thread_id: string; paths: string[] }

type Stage = { kb_id: string; stage_id: string; filename: string }
type Receipt = {
  kb_id?: string
  added: number
  failed: number
  items: { item: string }[]
  failed_items: { item: string; error: string }[]
  job_id?: string
}

export async function stageCatalogImport(kbId: string, source: ImportSource, signal: AbortSignal) {
  const options = { requiresAuth: true, signal }
  const stages: Stage[] = []
  const root = "/api/knowledge/files"
  if (source.kind === "files") {
    for (const file of source.files) {
      const data = new FormData()
      data.append("file", file)
      stages.push(await apiClient.apiPost<Stage, FormData>(
        `${root}/upload?kb_id=${encodeURIComponent(kbId)}`, data, options
      ))
    }
  } else if (source.kind === "url") {
    const body = { kb_id: kbId, url: source.url }
    stages.push(await apiClient.apiPost<Stage, typeof body>(`${root}/fetch-url`, body, options))
  } else {
    const body = { kb_id: kbId, thread_id: source.thread_id, paths: source.paths }
    const result = await apiClient.apiPost<{ items: Stage[] }, typeof body>(
      `${root}/import-workspace`, body, options
    )
    if (result.items.length !== source.paths.length) throw new Error(i18n.t("Incomplete workspace import"))
    stages.push(...result.items)
  }
  return stages
}

export async function registerCatalogImport(
  kbId: string, stages: Stage[], mode: "add" | "parse" | "index", signal: AbortSignal, ocrEngine?: string
) {
  const items = stages.map(stage => stage.stage_id)
  const names = new Map(stages.map(stage => [stage.stage_id, stage.filename]))
  if (!kbId || !items.length || names.size !== items.length ||
    stages.some(stage => !stage.stage_id || stage.kb_id !== kbId)) {
    throw new Error(i18n.t("Import receipt does not match this knowledge base"))
  }
  // 服务端根据暂存 ID 生成稳定的导入标识，重试沿用原清单。
  const ocr = ocrEngine && mode !== "add"
    ? { ocr_engine: ocrEngine, parser_method: ocrEngine === "disable" ? "plain" : "ocr" }
    : {}
  const body = { items, params: { auto_index: mode === "index", ...ocr } }
  const receipt = await apiClient.apiPost<Receipt, typeof body>(
    `${catalogPath(kbId)}/documents${mode === "add" ? "/add" : ""}`,
    body, { requiresAuth: true, signal }
  )
  // 登记接口通过已绑定的暂存件标识目标库。
  const returned = [...receipt.items, ...receipt.failed_items].map(row => row.item)
  if ((receipt.kb_id !== undefined && receipt.kb_id !== kbId) ||
    receipt.added !== receipt.items.length || receipt.failed !== receipt.failed_items.length ||
    returned.length !== items.length || new Set(returned).size !== items.length ||
    returned.some(item => !names.has(item))) {
    throw new Error(i18n.t("Import receipt does not match this knowledge base"))
  }
  return {
    added: receipt.added,
    jobId: receipt.job_id,
    errors: receipt.failed_items.map(row => `${names.get(row.item)} — ${row.error}`)
  }
}
