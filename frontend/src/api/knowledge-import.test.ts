// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest"
import { apiClient } from "@/api/client"
import { registerCatalogImport, stageCatalogImport } from "@/api/knowledge-import"

const kbId = "kb A"
const signal = new AbortController().signal
const options = { requiresAuth: true, signal }
const first = { kb_id: kbId, stage_id: "one", filename: "one.md" }
const second = { kb_id: kbId, stage_id: "two", filename: "two.md" }
const saved = { added: 1, failed: 0, items: [{ item: "one" }], failed_items: [] }
const docs = "/api/knowledge/knowledge-bases/kb%20A/documents"

afterEach(() => { vi.restoreAllMocks() })

it("stages each local file against the target and queues only the bound stage IDs", async () => {
  const post = vi.spyOn(apiClient, "apiPost")
    .mockResolvedValueOnce(first)
    .mockResolvedValueOnce(second)
    .mockResolvedValueOnce({
      added: 1, failed: 1, job_id: "job", items: [{ item: "one" }],
      failed_items: [{ item: "two", error: "conflict" }]
    })
  const files = [first, second].map(stage => new File(["text"], stage.filename))
  const stages = await stageCatalogImport(kbId, { kind: "files", files }, signal)
  expect(stages).toEqual([first, second])
  for (const [index, file] of files.entries()) {
    const [path, form, auth] = post.mock.calls[index]
    expect(path).toBe("/api/knowledge/files/upload?kb_id=kb%20A")
    expect((form as FormData).get("file")).toBe(file)
    expect(auth).toEqual(options)
  }
  await expect(registerCatalogImport(kbId, stages, "index", signal)).resolves.toEqual({
    added: 1, jobId: "job", errors: ["two.md — conflict"]
  })
  expect(post).toHaveBeenLastCalledWith(docs, { items: ["one", "two"], params: { auto_index: true } }, options)
})

it("fetches the URL server-side and reuses the same manifest on retry without parsing", async () => {
  const url = "https://example.test/page"
  const post = vi.spyOn(apiClient, "apiPost")
    .mockResolvedValueOnce(first)
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce(saved)
  const stages = await stageCatalogImport(kbId, { kind: "url", url }, signal)
  expect(post).toHaveBeenCalledWith("/api/knowledge/files/fetch-url", { kb_id: kbId, url }, options)
  await expect(registerCatalogImport(kbId, stages, "add", signal)).rejects.toThrow("offline")
  await expect(registerCatalogImport(kbId, stages, "add", signal)).resolves.toMatchObject({ added: 1, errors: [] })
  expect(post.mock.calls[1]).toEqual([docs + "/add", { items: ["one"], params: { auto_index: false } }, options])
  expect(post.mock.calls[2]).toEqual(post.mock.calls[1])
})

it("binds workspace files to a thread and refuses incomplete staging", async () => {
  const source = { kind: "workspace" as const, thread_id: "thread", paths: ["/workspace/one.md"] }
  const post = vi.spyOn(apiClient, "apiPost")
    .mockResolvedValueOnce({ items: [] })
    .mockResolvedValueOnce({ items: [first] })
    .mockResolvedValueOnce({ ...saved, job_id: "parse-job" })
  await expect(stageCatalogImport(kbId, source, signal)).rejects.toThrow()
  const stages = await stageCatalogImport(kbId, source, signal)
  expect(post).toHaveBeenCalledWith("/api/knowledge/files/import-workspace", {
    kb_id: kbId, thread_id: "thread", paths: source.paths
  }, options)
  await registerCatalogImport(kbId, stages, "parse", signal)
  expect(post).toHaveBeenLastCalledWith(docs, { items: ["one"], params: { auto_index: false } }, options)
})

it("rejects cross-base, duplicate and empty staging IDs before registration", async () => {
  const post = vi.spyOn(apiClient, "apiPost")
  for (const stages of [[{ ...first, kb_id: "other" }], [first, first], [{ ...first, stage_id: "" }], []]) {
    await expect(registerCatalogImport(kbId, stages, "index", signal)).rejects.toThrow()
  }
  expect(post).not.toHaveBeenCalled()
})

it.each([
  { ...saved, kb_id: "other" },
  { ...saved, added: 2 },
  { ...saved, items: [{ item: "other" }] },
  { ...saved, failed: 1, failed_items: [{ item: "one", error: "duplicate" }] }
])("rejects an unrelated or inconsistent registration receipt", async receipt => {
  vi.spyOn(apiClient, "apiPost").mockResolvedValueOnce(receipt)
  await expect(registerCatalogImport(kbId, [first], "index", signal)).rejects.toThrow()
})
