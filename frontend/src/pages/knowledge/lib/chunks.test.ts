import { expect, it } from "vitest"

import type { KnowledgeChunkHit } from "@/api/knowledge"
import { groupChunksByFile } from "./chunks"

function hit(fileId: string, index: number, fileName = "年度报告.pdf"): KnowledgeChunkHit {
  return {
    file_id: fileId, file_name: fileName, chunk_id: fileId + "-" + index, chunk_index: index,
    content: "正文", score: null, rerank_score: null, retrieval_rank: null, rerank_rank: null,
  }
}

it("keeps same-name documents separate and preserves result order within each file", () => {
  const results = [hit("b", 8), hit("a", 2), hit("b", 1), hit("unnamed", 0, "")]
  const groups = groupChunksByFile(results)

  expect(groups.map(({ fileId, fileName }) => [fileId, fileName])).toEqual([
    ["b", "年度报告.pdf"], ["a", "年度报告.pdf"], ["unnamed", "unnamed"],
  ])
  expect(groups.map(({ chunks }) => chunks.map((row) => row.chunk_id))).toEqual([["b-8", "b-1"], ["a-2"], ["unnamed-0"]])
  expect(new Set(groups.map((group) => group.key)).size).toBe(3)
})
