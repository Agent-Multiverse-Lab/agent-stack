import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import {
  generateEvaluationDataset,
  getEvaluationGraphStatus,
  startEvaluationRun,
  uploadEvaluationDataset,
  type EvaluationDataset,
} from "@/api/knowledge-evaluation"
import { installBrowserStubs } from "@/test/browserStubs"
import { EvaluationForms } from "./EvaluationForms"

vi.mock("@/api/knowledge-evaluation", () => ({
  generateEvaluationDataset: vi.fn(),
  getEvaluationGraphStatus: vi.fn(),
  startEvaluationRun: vi.fn(),
  uploadEvaluationDataset: vi.fn(),
}))
vi.mock("@/context/ModelContext", () => ({
  useOptionalModel: () => ({
    models: [{ id: "offline:answer", is_available: true }, { id: "offline:judge", is_available: true }],
  }),
}))

const dataset: EvaluationDataset = {
  kb_id: "k1", dataset_id: "a", name: "Answers", description: "", count: 2, target_count: 2,
  has_gold_answers: true, has_gold_chunks: true, created_at: "2026-12-27",
  generation_mode: null, generation_status: null, generation_error: null, generation_job_id: null,
  cancel_requested: false, can_resume: false,
}

const props = {
  kbId: "k1",
  datasets: [{ ...dataset, dataset_id: "r", name: "Retrieval", has_gold_answers: false }, dataset],
  onClose: vi.fn(),
  onSuccess: vi.fn(),
}

beforeEach(() => {
  vi.resetAllMocks()
  installBrowserStubs()
  vi.mocked(getEvaluationGraphStatus).mockResolvedValue({ indexed_chunks: 0 })
})
afterEach(cleanup)

async function choose(label: string, value: string) {
  fireEvent.click(screen.getByRole("combobox", { name: label }))
  const option = await screen.findByRole("option", { name: value })
  fireEvent.pointerDown(option)
  fireEvent.click(option)
}

it("reports malformed JSONL lines before sending, then uploads a replacement with trimmed metadata", async () => {
  render(<EvaluationForms {...props} mode="upload" />)
  const input = screen.getByLabelText("JSONL file")
  const submit = screen.getByRole("button", { name: "Upload" })
  fireEvent.change(input, { target: { files: [new File(["{}"], "a.json")] } })
  expect(submit).toHaveProperty("disabled", true)
  fireEvent.change(input, { target: { files: [new File(['{"query":"valid"}\n\n{}'], "a.jsonl")] } })
  fireEvent.click(submit)
  expect((await screen.findByRole("alert")).textContent).toContain("Line 3")
  expect(uploadEvaluationDataset).not.toHaveBeenCalled()
  const file = new File(['{"query":"valid"}'], "b.jsonl")
  fireEvent.change(input, { target: { files: [file] } })
  fireEvent.change(screen.getByLabelText("Benchmark name"), { target: { value: "  FAQ " } })
  fireEvent.change(screen.getByLabelText("Description (optional)"), { target: { value: "  Notes " } })
  fireEvent.click(submit)
  await waitFor(() => expect(uploadEvaluationDataset).toHaveBeenCalledWith("k1", file, "FAQ", "Notes"))
  expect(props.onSuccess).toHaveBeenCalledOnce()
})

it("requires a generation model and keeps graph expansion off with no indexed graph chunks", async () => {
  render(<EvaluationForms {...props} mode="generate" />)
  await screen.findByText("Graph enhancement requires indexed graph chunks.")
  expect(screen.getByRole("checkbox").hasAttribute("data-disabled")).toBe(true)
  fireEvent.change(screen.getByLabelText("Benchmark name"), { target: { value: "Example" } })
  expect(screen.getByRole("button", { name: "Generate" })).toHaveProperty("disabled", true)
  await choose("Question generation model", "offline:answer")
  fireEvent.click(screen.getByRole("button", { name: "Generate" }))
  await waitFor(() => expect(generateEvaluationDataset).toHaveBeenCalledWith("k1", {
    name: "Example", description: "", generation_mode: "vector", llm_model_spec: "offline:answer",
    count: 10, concurrency_count: 10, neighbors_count: 1, graph_expand_top_k: 1,
  }))
})

it("sends graph generation settings and keeps the form open after a rejected request", async () => {
  vi.mocked(getEvaluationGraphStatus).mockResolvedValue({ indexed_chunks: 1 })
  vi.mocked(generateEvaluationDataset).mockRejectedValue(new Error("Index changed"))
  render(<EvaluationForms {...props} mode="generate" />)
  fireEvent.change(screen.getByLabelText("Benchmark name"), { target: { value: "Example" } })
  await choose("Question generation model", "offline:answer")
  fireEvent.click(screen.getByRole("checkbox"))
  fireEvent.change(screen.getByLabelText("Graph expansion limit"), { target: { value: "2" } })
  fireEvent.change(screen.getByLabelText("Neighboring chunks"), { target: { value: "0" } })
  fireEvent.click(screen.getByRole("button", { name: "Generate" }))
  expect((await screen.findByRole("alert")).textContent).toContain("Index changed")
  expect(generateEvaluationDataset).toHaveBeenCalledWith("k1", expect.objectContaining({
    generation_mode: "graph_enhanced", graph_expand_top_k: 2, neighbors_count: 0,
  }))
  expect(props.onSuccess).not.toHaveBeenCalled()
})

it("uses the requested benchmark and submits only a complete model pair", async () => {
  render(<EvaluationForms {...props} mode="run" initialDatasetId="a" />)
  fireEvent.change(screen.getByLabelText("Evaluation name"), { target: { value: "  Trial " } })
  const submit = screen.getByRole("button", { name: "Run evaluation" })
  await choose("Answer model", "offline:answer")
  expect(submit).toHaveProperty("disabled", true)
  await choose("Judge model", "offline:judge")
  fireEvent.click(submit)
  await waitFor(() => expect(startEvaluationRun).toHaveBeenCalledWith("k1", {
    dataset_id: "a", name: "Trial", model_config: { answer_llm: "offline:answer", judge_llm: "offline:judge" },
  }))
})

it("clears selected models when switching to a retrieval-only benchmark", async () => {
  render(<EvaluationForms {...props} mode="run" initialDatasetId="a" />)
  await choose("Answer model", "offline:answer")
  await choose("Benchmark", "Retrieval (2)")
  expect(screen.queryByRole("combobox", { name: "Answer model" })).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Run evaluation" }))
  await waitFor(() => expect(startEvaluationRun).toHaveBeenCalledWith("k1", {
    dataset_id: "r", name: expect.stringMatching(/^eval-/), model_config: {},
  }))
})
