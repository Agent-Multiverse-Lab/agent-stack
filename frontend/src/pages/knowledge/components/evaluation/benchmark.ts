import type { EvaluationDataset } from "@/api/knowledge-evaluation"

export function isActive(status: EvaluationDataset["generation_status"]) {
  return status === "pending" || status === "running"
}

export function isReady(dataset: EvaluationDataset) {
  return dataset.count > 0 && dataset.count >= dataset.target_count && !isActive(dataset.generation_status)
}
