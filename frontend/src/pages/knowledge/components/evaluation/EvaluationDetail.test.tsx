import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

import { downloadEvaluationDataset, getEvaluationDataset, getEvaluationRun } from "@/api/knowledge-evaluation"
import type { EvaluationDataset, EvaluationRun } from "@/api/knowledge-evaluation"
import { installBrowserStubs } from "@/test/browserStubs"
import { EvaluationDetail } from "./EvaluationDetail"

vi.mock("@/api/knowledge-evaluation", () => ({
  getEvaluationDataset: vi.fn(), getEvaluationRun: vi.fn(), downloadEvaluationDataset: vi.fn()
}))

const dataset: EvaluationDataset = {
  kb_id: "kb1", dataset_id: "ds1", name: "Support", description: "Returns",
  count: 21, target_count: 21, has_gold_answers: true, has_gold_chunks: true,
  created_at: "2026-01-01T00:00:00Z", generation_mode: null, generation_status: null,
  generation_error: null, generation_job_id: null, cancel_requested: false, can_resume: false
}
const run: EvaluationRun = {
  run_id: "r1", dataset_id: dataset.dataset_id, name: "First attempt", status: "completed", total: 21,
  completed: 21, failed: 1, cancel_requested: false, model_config: { answer_llm: "test:model", judge_llm: "test:judge" },
  created_at: dataset.created_at, started_at: dataset.created_at, finished_at: "2026-01-01T00:01:00Z", error: null,
  report: { metrics: { answer_correctness: 0.5, "recall@10": 0.8 }, overall_score: 0.5 }
}
const failed = { success: false as const, query: "How much?", error: "Service unavailable" }
const graded = {
  success: true as const,
  detail: {
    query_text: "Refund deadline?", generated_answer: "Two months", gold_answer: "30 days", gold_chunk_ids: ["ref:2"],
    retrieved_chunks: [{ metadata: { chunk_id: "ref:2" }, content: "Request within 30 days" }],
    metrics: { score: 0, "recall@10": 1 }
  },
  retrieval_scores: { "recall@10": 1 }, answer_scores: { score: 0, reasoning: "Wrong deadline" }
}

beforeEach(() => {
  vi.resetAllMocks()
  installBrowserStubs()
})
afterEach(cleanup)

async function chooseOption(name: string | RegExp) {
  const option = await screen.findByRole("option", { name })
  fireEvent.pointerDown(option)
  fireEvent.click(option)
}

it("pages through questions, filters only the current page, downloads and navigates back", async () => {
  const onBack = vi.fn()
  vi.mocked(getEvaluationDataset).mockResolvedValueOnce({
    ...dataset, items: [
      { query: "Returns", gold_answer: "Within 30 days", gold_chunk_ids: ["ref:2"] },
      { query: "Warranty", gold_answer: null, gold_chunk_ids: ["ref:4"] }
    ]
  }).mockResolvedValueOnce({ ...dataset, items: [{ query: "Coverage", gold_answer: "Full", gold_chunk_ids: [] }] })
  render(<EvaluationDetail kbId="kb1" dataset={dataset} runs={[run]} onBack={onBack} />)
  expect(await screen.findByText("Warranty")).toBeTruthy()
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "ref:2" } })
  expect(screen.queryByText("Warranty")).toBeNull()
  expect(screen.getByText("Within 30 days")).toBeTruthy()
  expect(getEvaluationDataset).toHaveBeenCalledTimes(1)
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "" } })
  fireEvent.click(screen.getByRole("button", { name: "Next page" }))
  expect(await screen.findByText("Coverage")).toBeTruthy()
  expect(getEvaluationDataset).toHaveBeenLastCalledWith("kb1", "ds1", 2, 20)
  expect(screen.getByText("21", { selector: "td" })).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Download" }))
  expect(downloadEvaluationDataset).toHaveBeenCalledWith(dataset)
  expect(getEvaluationRun).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole("button", { name: "Back to list" }))
  expect(onBack).toHaveBeenCalledOnce()
})

it("shows reference evidence and judge feedback, separating incorrect answers from failed queries", async () => {
  vi.mocked(getEvaluationRun).mockResolvedValueOnce({ ...run, results: [graded, failed], filtered: 21 })
    .mockResolvedValueOnce({ ...run, results: [failed], filtered: 1 })
  render(<EvaluationDetail kbId="kb1" dataset={dataset} runs={[run]} initialRunId="r1" onBack={vi.fn()} />)
  expect(await screen.findByText("Refund deadline?")).toBeTruthy()
  expect(screen.getByText("30 days")).toBeTruthy()
  expect(screen.getByText("Two months")).toBeTruthy()
  expect(screen.getByText("Wrong deadline")).toBeTruthy()
  expect(screen.getByText("Incorrect")).toBeTruthy()
  expect(screen.getByText("80.0%")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: /Retrieved chunks/ }))
  expect(await screen.findByText("Request within 30 days")).toBeTruthy()
  expect(screen.getByText("Matched")).toBeTruthy()
  fireEvent.click(screen.getByRole("combobox", { name: "Filter results" }))
  await chooseOption("Failed queries")
  await waitFor(() => expect(getEvaluationRun).toHaveBeenLastCalledWith("kb1", "r1", 1, 20, "failed"))
  expect(await screen.findByText("Service unavailable")).toBeTruthy()
  expect(screen.queryByText("Refund deadline?")).toBeNull()
  expect(await screen.findByRole("button", { name: "Next page" })).toHaveProperty("disabled", true)
  expect(getEvaluationDataset).not.toHaveBeenCalled()
})

it("ignores late responses after switching runs and refreshes results on completion", async () => {
  const second: EvaluationRun = { ...run, name: "New attempt", run_id: "r2", status: "running", completed: 20, report: null }
  let resolve!: (data: Awaited<ReturnType<typeof getEvaluationRun>>) => void
  vi.mocked(getEvaluationRun)
    .mockImplementationOnce(() => new Promise(done => { resolve = done }))
    .mockResolvedValueOnce({ ...second, results: [failed], filtered: 20 })
    .mockResolvedValueOnce({ ...second, status: "completed", results: [graded], filtered: 21 })
  const props = { kbId: "kb1", dataset, initialRunId: "r1", onBack: vi.fn() }
  const { rerender } = render(<EvaluationDetail {...props} runs={[run, second]} />)
  fireEvent.click(screen.getByRole("combobox", { name: "Evaluation run" }))
  await chooseOption(/New attempt/)
  expect(await screen.findByText("Service unavailable")).toBeTruthy()
  await act(async () => resolve({ ...run, results: [graded], filtered: 21 }))
  expect(screen.queryByText("Refund deadline?")).toBeNull()
  rerender(<EvaluationDetail {...props} runs={[run, { ...second, completed: 21, status: "completed" }]} />)
  expect(await screen.findByText("Refund deadline?")).toBeTruthy()
  expect(getEvaluationRun).toHaveBeenLastCalledWith("kb1", "r2", 1, 20, undefined)
})

it("retries a failed page request without switching the selected run", async () => {
  vi.mocked(getEvaluationRun).mockRejectedValueOnce(new Error("Connection lost"))
    .mockResolvedValueOnce({ ...run, results: [graded], filtered: 21 })
  render(<EvaluationDetail kbId="kb1" dataset={dataset} runs={[run]} initialRunId="r1" onBack={vi.fn()} />)
  expect((await screen.findByRole("alert")).textContent).toContain("Connection lost")
  fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  expect(await screen.findByText("Refund deadline?")).toBeTruthy()
  expect(getEvaluationRun).toHaveBeenCalledTimes(2)
})
