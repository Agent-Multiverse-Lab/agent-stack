import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react"

import { listKnowledgeTasks } from "@/api/knowledge"
import type { KnowledgeTask } from "@/api/knowledge"
import { KnowledgeTasksPanel } from "@/pages/knowledge/components/KnowledgeTasksPanel"
import { installBrowserStubs } from "@/test/browserStubs"

vi.mock("@/api/knowledge", () => ({
  listKnowledgeTasks: vi.fn(),
  cancelKnowledgeTask: vi.fn(),
  retryKnowledgeParse: vi.fn(),
  saveKnowledgeDownload: vi.fn()
}))

function makeTask(overrides: Partial<Omit<KnowledgeTask, "operation" | "report">> & { operation?: string; report?: unknown }): KnowledgeTask {
  return {
    task_id: "task-1",
    kb_id: "kb-1",
    operation: "parse",
    status: "completed",
    total: 1,
    completed: 1,
    failed: 0,
    results: [],
    report: null,
    error: null,
    created_at: "2026-01-01T00:00:00Z",
    finished_at: "2026-01-01T00:01:00Z",
    ...overrides
  } as KnowledgeTask
}

beforeEach(() => {
  vi.resetAllMocks()
  installBrowserStubs()
})

afterEach(() => {
  vi.useRealTimers()
  cleanup()
})

it("renders labels for benchmark, evaluation_run, and unknown operations without crashing on non-retrieval reports", async () => {
  vi.mocked(listKnowledgeTasks).mockResolvedValue([
    makeTask({
      task_id: "task-bench",
      operation: "benchmark",
      report: { dataset_id: "ds-1", count: 12 }
    }),
    makeTask({
      task_id: "task-eval-run",
      operation: "evaluation_run",
      report: { dataset_id: "ds-1", metrics: { mrr: 0.75 }, overall_score: 0.82 }
    }),
    makeTask({
      task_id: "task-custom",
      operation: "custom_sync",
      report: { synced: true }
    })
  ])

  const { container } = render(<KnowledgeTasksPanel kbId="kb-1" />)

  expect(await screen.findByRole("button", { name: "Generate dataset" })).toBeTruthy()
  expect(screen.getByRole("button", { name: "Run evaluation" })).toBeTruthy()
  expect(screen.getByRole("button", { name: "custom_sync" })).toBeTruthy()

  fireEvent.click(screen.getByRole("button", { name: "Generate dataset" }))
  expect(screen.getByRole("heading", { name: "Generate dataset results" })).toBeTruthy()
  const benchPre = container.querySelector("pre")
  expect(benchPre).not.toBeNull()
  expect(benchPre?.textContent).toContain('"dataset_id": "ds-1"')
  expect(benchPre?.textContent).toContain('"count": 12')
  expect(screen.queryByText(/Recommended Top K/)).toBeNull()

  fireEvent.click(screen.getByRole("button", { name: "Run evaluation" }))
  expect(screen.getByRole("heading", { name: "Run evaluation results" })).toBeTruthy()
  const evalRunPre = container.querySelector("pre")
  expect(evalRunPre?.textContent).toContain('"overall_score": 0.82')

  fireEvent.click(screen.getByRole("button", { name: "custom_sync" }))
  expect(screen.getByRole("heading", { name: "custom_sync results" })).toBeTruthy()
  expect(container.querySelector("pre")?.textContent).toContain('"synced": true')
})

it("renders structured retrieval report for valid retrieval evaluation schema and falls back on malformed report", async () => {
  vi.mocked(listKnowledgeTasks).mockResolvedValue([
    makeTask({
      task_id: "task-valid-eval",
      operation: "evaluate",
      report: {
        selection: { recommended_top_k: 5 },
        summary_by_k: [
          {
            split: "validation",
            k: 5,
            query_count: 10,
            hit_rate: 0.9,
            precision: 0.6,
            recall: 0.8,
            f1: 0.6857
          }
        ],
        queries: [
          {
            query_id: "q1",
            query: "What is the refund window?",
            relevant_chunk_ids: ["file-1:0"],
            retrieved_chunk_ids: ["file-1:0", "file-1:1"],
            matched_chunk_ids: ["file-1:0"]
          }
        ]
      }
    }),
    makeTask({
      task_id: "task-bad-eval",
      operation: "evaluate",
      report: { unexpected: "shape" }
    })
  ])

  const { container } = render(<KnowledgeTasksPanel kbId="kb-1" />)
  const evalButtons = await screen.findAllByRole("button", { name: "Retrieval evaluation" })

  fireEvent.click(evalButtons[0]!)
  expect(screen.getByText("Recommended Top K: 5")).toBeTruthy()
  expect(screen.getByText("What is the refund window?")).toBeTruthy()
  expect(container.querySelector("pre")).toBeNull()

  fireEvent.click(evalButtons[1]!)
  expect(screen.queryByText(/Recommended Top K/)).toBeNull()
  expect(container.querySelector("pre")?.textContent).toContain('"unexpected": "shape"')
})

it("recovers from transient polling errors via backoff and shows retry banner after repeated failures", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
  const runningTask = makeTask({ task_id: "task-run", status: "running", completed: 0, total: 1 })
  const completedTask = makeTask({ task_id: "task-run", status: "completed", completed: 1, total: 1 })

  vi.mocked(listKnowledgeTasks)
    .mockResolvedValueOnce([runningTask])
    .mockRejectedValueOnce(new Error("Temporary blip"))
    .mockResolvedValueOnce([completedTask])

  await act(async () => {
    render(<KnowledgeTasksPanel kbId="kb-1" />)
  })
  expect(screen.getByText("Running")).toBeTruthy()

  await act(async () => {
    await vi.advanceTimersByTimeAsync(2000)
  })
  expect(screen.getByRole("alert")).toBeTruthy()
  expect(screen.getByText("Temporary blip")).toBeTruthy()

  await act(async () => {
    await vi.advanceTimersByTimeAsync(4000)
  })
  expect(screen.getByText("Completed")).toBeTruthy()
  expect(screen.queryByRole("alert")).toBeNull()
})

it("shows polling paused banner after max backoff retries and resumes when user clicks retry", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
  const runningTask = makeTask({ task_id: "task-run", status: "running", completed: 0, total: 1 })
  const completedTask = makeTask({ task_id: "task-run", status: "completed", completed: 1, total: 1 })

  vi.mocked(listKnowledgeTasks)
    .mockResolvedValueOnce([runningTask])
    .mockRejectedValueOnce(new Error("Gateway 502"))
    .mockRejectedValueOnce(new Error("Gateway 502"))
    .mockRejectedValueOnce(new Error("Gateway 502"))
    .mockRejectedValueOnce(new Error("Gateway 502"))
    .mockResolvedValueOnce([completedTask])

  await act(async () => {
    render(<KnowledgeTasksPanel kbId="kb-1" />)
  })
  expect(screen.getByText("Running")).toBeTruthy()

  for (const delay of [2000, 4000, 8000, 16000]) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(delay)
    })
  }

  expect(screen.getByText(/Polling paused/)).toBeTruthy()
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Retry" }))
  })
  expect(screen.getByText("Completed")).toBeTruthy()
  expect(screen.queryByText(/Polling paused/)).toBeNull()
})

it("highlights selected task row, scrolls report into view, closes report, and avoids nested scroll when embedded", async () => {
  const scrollIntoView = vi.fn()
  HTMLElement.prototype.scrollIntoView = scrollIntoView
  vi.mocked(listKnowledgeTasks).mockResolvedValue([
    makeTask({
      task_id: "task-1",
      operation: "parse",
      results: [{ file_id: "f1", success: true }],
      file_names: { f1: "doc.pdf" }
    })
  ])

  const { container } = render(<KnowledgeTasksPanel kbId="kb-1" embedded />)
  const rootDiv = container.firstElementChild as HTMLElement
  expect(rootDiv.className).not.toContain("h-full")
  expect(rootDiv.className).not.toContain("overflow-auto")

  const taskBtn = await screen.findByRole("button", { name: "Parse" })
  fireEvent.click(taskBtn)

  const row = taskBtn.closest("tr")
  expect(row?.className).toContain("bg-selection/60")
  expect(screen.getByRole("heading", { name: "Parse results" })).toBeTruthy()
  expect(scrollIntoView).toHaveBeenCalled()

  fireEvent.click(screen.getByRole("button", { name: "Close" }))
  expect(screen.queryByRole("heading", { name: "Parse results" })).toBeNull()
  expect(row?.className).not.toContain("bg-selection/60")
})

it("shows a spinner on running tasks and visually distinguishes cancelled from running badges", async () => {
  vi.mocked(listKnowledgeTasks).mockResolvedValue([
    makeTask({ task_id: "task-running", status: "running", completed: 0, total: 2 }),
    makeTask({ task_id: "task-cancelled", status: "cancelled", completed: 1, total: 2 })
  ])

  render(<KnowledgeTasksPanel kbId="kb-1" />)
  const runningBadge = (await screen.findByText("Running")).closest("[data-slot='badge']") ?? screen.getByText("Running")
  const cancelledBadge = screen.getByText("Cancelled").closest("[data-slot='badge']") ?? screen.getByText("Cancelled")
  expect(runningBadge.querySelector("svg")).not.toBeNull()
  expect(cancelledBadge.querySelector("svg")).toBeNull()
  expect(runningBadge.className).not.toBe(cancelledBadge.className)
})
