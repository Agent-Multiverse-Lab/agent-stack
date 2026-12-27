import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import {
  cancelEvaluationJob, deleteEvaluationDataset, deleteEvaluationRun, downloadEvaluationDataset,
  listEvaluationDatasets, listEvaluationRuns, resumeEvaluationDataset,
  type EvaluationDataset, type EvaluationRun,
} from "@/api/knowledge-evaluation"
import { installBrowserStubs } from "@/test/browserStubs"
import { EvaluationWorkspace } from "./EvaluationWorkspace"

vi.mock("@/api/knowledge-evaluation", () => ({
  cancelEvaluationJob: vi.fn(), deleteEvaluationDataset: vi.fn(), deleteEvaluationRun: vi.fn(),
  downloadEvaluationDataset: vi.fn(), listEvaluationDatasets: vi.fn(), listEvaluationRuns: vi.fn(),
  resumeEvaluationDataset: vi.fn(),
}))

const props = { kbId: "kb-1", active: true, canManage: true, supportsDocuments: true }
const dataset: EvaluationDataset = {
  kb_id: "kb-1", dataset_id: "ds1", name: "Shipping", description: "", count: 3, target_count: 3,
  has_gold_answers: true, has_gold_chunks: true, created_at: "2026-01-01T00:00:00Z",
  generation_mode: null, generation_status: null, generation_error: null, generation_job_id: null,
  cancel_requested: false, can_resume: false,
}
const run: EvaluationRun = {
  run_id: "r1", dataset_id: "ds1", name: "Trial", status: "completed", total: 3, completed: 3, failed: 0,
  cancel_requested: false, model_config: {}, created_at: dataset.created_at, started_at: dataset.created_at,
  finished_at: dataset.created_at, error: null, report: { metrics: { "recall@10": 0.75 }, overall_score: 0 },
}

beforeEach(() => {
  vi.resetAllMocks()
  installBrowserStubs()
  vi.mocked(listEvaluationDatasets).mockResolvedValue([dataset])
  vi.mocked(listEvaluationRuns).mockResolvedValue([run])
})
afterEach(cleanup)

it("loads on activation, displays zero scores and keeps read access separate from management", async () => {
  const view = render(<EvaluationWorkspace {...props} active={false} canManage={false} />)
  expect(listEvaluationDatasets).not.toHaveBeenCalled()
  view.rerender(<EvaluationWorkspace {...props} canManage={false} />)
  expect(await screen.findByText("Trial")).toBeTruthy()
  expect(screen.getByText("75.0%")).toBeTruthy()
  expect(screen.getByText("0.0%")).toBeTruthy()
  expect(screen.queryByRole("button", { name: /Delete|Upload|Generate|New evaluation|Run evaluation/ })).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Download Shipping" }))
  expect(downloadEvaluationDataset).toHaveBeenCalledWith(dataset)
})

it("requires confirmation and only allows deleting a benchmark after all its runs are gone", async () => {
  render(<EvaluationWorkspace {...props} />)
  const remove = await screen.findByRole("button", { name: "Delete benchmark Shipping" })
  expect(remove).toHaveProperty("disabled", true)
  fireEvent.click(screen.getByRole("button", { name: "Delete run Trial" }))
  expect(deleteEvaluationRun).not.toHaveBeenCalled()
  vi.mocked(listEvaluationRuns).mockResolvedValue([])
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete run" }))
  expect(deleteEvaluationRun).toHaveBeenCalledWith("kb-1", "r1")
  await waitFor(() => expect(remove).toHaveProperty("disabled", false))
  fireEvent.click(remove)
  const dialog = await screen.findByRole("dialog")
  expect(deleteEvaluationDataset).not.toHaveBeenCalled()
  vi.mocked(deleteEvaluationDataset).mockRejectedValueOnce(new Error("Still in use"))
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete benchmark" }))
  expect((await within(dialog).findByRole("alert")).textContent).toBe("Still in use")
  expect(deleteEvaluationDataset).toHaveBeenCalledWith("ds1")
})

it("cancels the latest generation job and resumes the same partial benchmark without offering a run", async () => {
  const partial: EvaluationDataset = { ...dataset, count: 1, generation_mode: "vector", generation_status: "running", generation_job_id: "latest" }
  vi.mocked(listEvaluationDatasets).mockResolvedValue([partial])
  vi.mocked(listEvaluationRuns).mockResolvedValue([])
  render(<EvaluationWorkspace {...props} />)
  fireEvent.click(await screen.findByRole("button", { name: "Cancel task" }))
  expect(cancelEvaluationJob).not.toHaveBeenCalled()
  vi.mocked(listEvaluationDatasets).mockResolvedValue([{ ...partial, generation_status: "cancelled", can_resume: true }])
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Cancel task" }))
  expect(cancelEvaluationJob).toHaveBeenCalledWith("kb-1", "latest")
  const resume = await screen.findByRole("button", { name: "Resume generation" })
  expect(screen.getByRole("button", { name: "New evaluation" })).toHaveProperty("disabled", true)
  expect(screen.getByRole("button", { name: "Download Shipping" })).toHaveProperty("disabled", true)
  vi.mocked(listEvaluationDatasets).mockResolvedValue([dataset])
  fireEvent.click(resume)
  expect(resumeEvaluationDataset).toHaveBeenCalledWith("kb-1", "ds1")
  expect(await screen.findByRole("button", { name: "Run evaluation" })).toBeTruthy()
})

it("retries a failed load and hides generation for an external source", async () => {
  vi.mocked(listEvaluationRuns).mockRejectedValueOnce(new Error("Network interrupted"))
  render(<EvaluationWorkspace {...props} supportsDocuments={false} />)
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }))
  expect(await screen.findByText("Trial")).toBeTruthy()
  expect(screen.queryByRole("button", { name: "Generate benchmark" })).toBeNull()
  expect(screen.getByRole("button", { name: "Upload benchmark" })).toBeTruthy()
})
