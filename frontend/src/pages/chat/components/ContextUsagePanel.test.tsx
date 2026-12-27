import { cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react"
import { afterEach, expect, it, vi } from "vitest"
import { getAgentContext } from "@/api/agent"
import type { AgentContext } from "@/types/agent"
import { contextUsage, formatTokens } from "../context-usage"
import { useSummaryThreshold } from "../hooks/useSummaryThreshold"
import { inspectMessages } from "../message-inspection"
import type { ChatMessage } from "../types"
import { ContextUsagePanel } from "./ContextUsagePanel"
import { ContextUsageRing } from "./ContextUsageRing"

vi.mock("@/api/agent", () => ({ getAgentContext: vi.fn() }))
afterEach(() => { cleanup(); vi.resetAllMocks() })

function call(id: number, input: number | null, cache?: number, thread = "main"): ChatMessage {
  return { type: "ai", payload: { type: "audit", event: {
    thread_id: thread, message_id: id, run: { run_id: "run-" + id, model_spec: "model-" + id },
    role: "assistant", is_model_operation: true,
    usage: input === null ? null : {
      input_tokens: input, output_tokens: 8, total_tokens: input + 8, cache_read_tokens: cache, reasoning_tokens: 5,
    },
  } } }
}

it("counts each model operation once while comparing only the latest input to the threshold", () => {
  const first = call(1, 256, 128)
  const history = inspectMessages([first, first, call(2, 768), call(3, 500, 10, "other")], "main")
  expect(history.summary).toMatchObject({ calls: 2, input: 1024, output: 16, total: 1040, cache: 128, observedInput: 256 })
  const usage = contextUsage(history.latest, 1)
  expect(usage).toEqual({ used: 768, limit: 1024, ratio: 0.75, tone: "text-warning" })
  render(<ContextUsagePanel history={history} usage={usage} hasEarlier />)
  expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("75")
  expect(screen.getByText("50%")).toBeTruthy()
  expect(screen.getByText("Reported tokens (partial)")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: /Est. context usage/ }))
  expect(screen.getByText("model-1")).toBeTruthy()
  expect(screen.getByText("model-2")).toBeTruthy()
  expect(screen.getByText(/Only loaded messages/)).toBeTruthy()
  expect(screen.getByText("Input 768 · Output 8")).toBeTruthy()
})

it("keeps the ring actionable without a reading and distinguishes missing measurements from zero", () => {
  const history = inspectMessages([call(1, 2048), call(2, null)], "main")
  const usage = contextUsage(history.latest, 1)
  expect(usage.ratio).toBeNull()
  expect(history.summary).toMatchObject({ total: 2056, missing: 1 })
  const toggle = vi.fn()
  render(<><ContextUsageRing usage={usage} open={false} onToggle={toggle} />
    <ContextUsagePanel history={history} usage={usage} hasEarlier={false} /></>)
  fireEvent.click(screen.getByRole("button", { name: "Context usage" }))
  expect(toggle).toHaveBeenCalledOnce()
  expect(screen.queryByRole("progressbar")).toBeNull()
  expect(screen.getByText("Latest input not reported")).toBeTruthy()
  const zero = inspectMessages([call(1, 0, 0)], "main").latest
  expect(contextUsage(zero, 1).ratio).toBe(0)
  expect(contextUsage(zero, null).ratio).toBeNull()
})

it("uses compact decimal hints, binary detail units, and bounded pressure warnings", () => {
  expect(formatTokens(51800, 1000)).toBe("51.8K")
  expect(formatTokens(1023)).toBe("1023")
  expect(formatTokens(1024)).toBe("1K")
  expect(formatTokens(2560000)).toBe("2.5M")
  const history = inspectMessages([call(1, 2048)], "main")
  const usage = contextUsage(history.latest, 1)
  expect(usage).toMatchObject({ ratio: 1, tone: "text-destructive" })
  render(<ContextUsagePanel history={history} usage={usage} hasEarlier={false} />)
  fireEvent.click(screen.getByRole("button"))
  expect(screen.getByText(/Context usage is high/)).toBeTruthy()
})

it("does not reuse a threshold after switching agents or failing to read the configuration", async () => {
  const read = vi.mocked(getAgentContext)
  read.mockResolvedValueOnce({ summary_threshold: 80 } as AgentContext).mockRejectedValueOnce(new Error("offline"))
  const { result, rerender } = renderHook((id: string) => useSummaryThreshold(id), { initialProps: "first" })
  await waitFor(() => expect(result.current).toBe(80))
  rerender("other")
  expect(read.mock.calls[0][1]?.aborted).toBe(true)
  expect(result.current).toBeNull()
})
