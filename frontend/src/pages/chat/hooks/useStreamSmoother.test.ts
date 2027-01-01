import { cleanup, renderHook } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

import { useStreamSmoother, type StreamTextChunk } from "./useStreamSmoother"

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal("matchMedia", () => ({ matches: false }))
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

function chunk(threadId: string, runId: string, content: string): StreamTextChunk {
  return { threadId, runId, messageId: "same-id", createdAt: null, content }
}

it("flushes a run across threads without consuming a different run with the same message ID", () => {
  const append = vi.fn()
  const { result } = renderHook(() => useStreamSmoother(append))
  const main = chunk("parent", "run", "正文")
  const child = chunk("child", "run", "子任务")
  const other = chunk("other", "later", "待丢弃")
  for (const part of [main, child, other]) result.current.pushChunk(part)
  append.mockClear()

  result.current.flushRun("run")
  result.current.flushThread("parent")
  result.current.resetRun("later")
  vi.advanceTimersByTime(2000)

  expect(append.mock.calls).toEqual([[[main, child]]])
})

it("emits complete graphemes and preserves the unflushed suffix exactly once", () => {
  const pieces: string[] = []
  const { result } = renderHook(() => useStreamSmoother((chunks) => {
    for (const part of chunks) if (part.content) pieces.push(part.content)
  }))
  const cluster = "👩🏽‍💻"
  const content = cluster.repeat(8)
  result.current.pushChunk(chunk("t", "run", content))
  vi.advanceTimersByTime(320)
  expect(pieces.length).toBeGreaterThan(0)
  expect(pieces.join("").length).toBeLessThan(content.length)

  result.current.flushThread("t")
  vi.advanceTimersByTime(2000)
  expect(pieces.join("")).toBe(content)
  for (const piece of pieces) expect(piece.replaceAll(cluster, "")).toBe("")
})

it("delivers buffered text before switching to reduced motion and cancels outstanding frames on unmount", () => {
  const append = vi.fn()
  const { result, unmount } = renderHook(() => useStreamSmoother(append))
  const before = chunk("t", "run", "before")
  const after = chunk("t", "run", "after")
  result.current.pushChunk(before)
  result.current.pushChunk(chunk("other", "later", "stale"))
  append.mockClear()

  vi.stubGlobal("matchMedia", () => ({ matches: true }))
  result.current.pushChunk(after)
  unmount()
  vi.advanceTimersByTime(2000)

  expect(append.mock.calls).toEqual([[[before, after]]])
})
