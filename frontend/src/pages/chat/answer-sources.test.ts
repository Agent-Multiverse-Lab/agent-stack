import { describe, expect, it } from "vitest"

import { collectAnswerSources, webEvidence } from "./answer-sources"
import type { ChatMessage } from "./types"

function tool(name: string, output: unknown, overrides: Record<string, unknown> = {}): ChatMessage {
  return {
    type: "ai",
    payload: {
      type: "tool",
      event: { type: "tool_call", status: "completed", thread_id: "current", run_id: "r1", name, output, ...overrides },
    },
  }
}

describe("answer sources", () => {
  const page = { url: "https://example.org/notes", title: "Notes", snippet: " short ", raw_content: "long", score: 0, score_max: 3 }

  it("reconciles live structured results and replayed text without duplicating evidence", () => {
    const live = tool("web_search", { artifact: { structured_content: { results: [page] } }, content: "fallback" })
    const replay = tool("web_search", [{ type: "text", text: JSON.stringify([page]) }], { run_id: undefined, run: { run_id: "r1" } })
    const updated = tool("web_fetch", { url: page.url, content: "second excerpt" })
    const prior = collectAnswerSources([live], "current")

    expect(prior).toEqual([{ kind: "web", url: page.url, title: "Notes", excerpt: "short", relevance: "0.00 / 3" }])
    expect(collectAnswerSources([replay], "current")).toEqual(prior)
    expect(collectAnswerSources([replay, updated], "current", prior)).toEqual([
      ...prior,
      { kind: "web", url: page.url, title: "example.org", excerpt: "second excerpt" },
    ])
    expect(prior).toHaveLength(1)
  })

  it("only cites successful, attributable search results from this thread", () => {
    const result = { results: [page] }
    const messages = [
      tool("web_search", result, { thread_id: "other" }),
      tool("web_search", result, { status: "running" }),
      tool("web_search", result, { error: "failed" }),
      tool("web_search", result, { run_id: "" }),
      tool("web_search", { ...result, status: "error" }),
      tool("web_search", { content: "truncated {" }),
      tool("other_tool", result),
    ]
    expect(collectAnswerSources(messages, "current")).toEqual([])
  })

  it("drops unusable links and keeps the good result from the same payload", () => {
    const results = [
      { ...page, url: "https://user:password@example.org/" },
      { ...page, url: "javascript:void(0)" },
      { ...page, url: "/relative" },
      { url: "https://example.org/empty", snippet: " " },
      page,
    ]
    expect(collectAnswerSources([tool("web_search", { results })], "current").map((row) => row.excerpt)).toEqual(["short"])
    expect(webEvidence({ score: Infinity, relevant_content: "summary" })).toEqual({ excerpt: "summary" })
  })

  it("keeps identical excerpts from different knowledge revisions or generations addressable", () => {
    const hit = { file_id: "f", chunk_id: "part", file_name: "report", content: "unchanged" }
    const one = { ...hit, source: { revision: 1, generation: "a", start_line: 3, end_line: 4 } }
    const two = { ...hit, source: { ...one.source, revision: 2 } }
    const rebuilt = { ...hit, source: { ...two.source, generation: "b" } }
    const calls = [
      tool("knowledge_search", { kb_id: "kb", hits: [one, { ...one, chunk_id: "" }] }),
      tool("knowledge_search", { kb_id: "kb", citations: [one, two, rebuilt] }),
    ]

    expect(collectAnswerSources(calls, "current")).toEqual([one, two, rebuilt].map(({ source }) => ({
      kind: "knowledge", kbId: "kb", fileId: "f", chunkId: "part", title: "report", excerpt: "unchanged", source,
    })))
  })
})
