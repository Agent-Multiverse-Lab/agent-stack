import { afterEach, expect, it, vi } from "vitest"

import { apiClient } from "@/api/client"
import { startKnowledgeTask, uploadKnowledgeFile } from "@/api/knowledge"

afterEach(() => { vi.restoreAllMocks() })

it("submits explicit false flags and omits unspecified upload options on the authenticated endpoint", async () => {
  const post = vi.spyOn(apiClient, "apiPost").mockResolvedValue({})
  const file = new File(["contents"], "note.txt")
  await uploadKnowledgeFile("a/b", file, "folder", { auto_parse: true, auto_index: false })
  await uploadKnowledgeFile("a/b", file, null, { auto_parse: false })
  await uploadKnowledgeFile("a/b", file)
  expect(post).toHaveBeenCalledWith("/api/knowledge/bases/a%2Fb/files", expect.any(FormData), { requiresAuth: true })
  const form = (i: number) => post.mock.calls[i]![1] as FormData
  expect(form(0).get("folder_id")).toEqual("folder")
  expect(form(0).get("auto_parse")).toEqual("true")
  expect(form(0).get("auto_index")).toEqual("false")
  expect(form(1).get("auto_parse")).toEqual("false")
  expect(form(1).has("auto_index")).toBe(false)
  expect(form(2).has("auto_parse")).toBe(false)
  expect(form(2).has("auto_index")).toBe(false)
})

it("sends task params only for explicit overrides", async () => {
  const post = vi.spyOn(apiClient, "apiPost").mockResolvedValue({})
  const params = { chunk_preset_id: "book" as const, chunk_parser_config: { chunk_token_num: 768, overlapped_percent: 8 } }
  await startKnowledgeTask("a/b", "index", ["a", "b"], params)
  await startKnowledgeTask("a/b", "index", ["c"])
  expect(post).toHaveBeenNthCalledWith(1, "/api/knowledge/bases/a%2Fb/tasks",
    { operation: "index", file_ids: ["a", "b"], params }, { requiresAuth: true })
  expect(post).toHaveBeenNthCalledWith(2, "/api/knowledge/bases/a%2Fb/tasks",
    { operation: "index", file_ids: ["c"] }, { requiresAuth: true })
})
