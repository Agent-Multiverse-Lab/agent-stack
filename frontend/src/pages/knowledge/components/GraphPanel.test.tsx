import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react"

import { getKnowledgeFileMarkdown, getKnowledgeGraph, listKnowledgeFiles, searchKnowledgeEntities } from "@/api/knowledge"
import type { KnowledgeGraphResponse } from "@/api/knowledge"
import { installBrowserStubs } from "@/test/browserStubs"
import { GraphPanel } from "./GraphPanel"
import { allGraph, projectGraph } from "./graphView"

vi.mock("@/api/knowledge", () => ({
  getKnowledgeGraph: vi.fn(),
  listKnowledgeFiles: vi.fn(),
  searchKnowledgeEntities: vi.fn(),
  getKnowledgeFileMarkdown: vi.fn()
}))

const line = { generation: "g1", revision: 1, start_line: 2, end_line: 2 }
const graph: KnowledgeGraphResponse = {
  kb_id: "kb",
  nodes: [
    { entity_id: "x", name: "Archive", description: "Historical collection", file_id: "a", type: "Collection" },
    { entity_id: "y", name: "Kai", description: "Archivist", file_id: "b", type: "Person" },
    { entity_id: "z", name: "Wei", description: "Co-author", file_id: "b", type: "Person" }
  ],
  edges: [
    { relation_id: "r1", source_entity_id: "y", target_entity_id: "x", type: "Curates", file_id: "a", source: line },
    { relation_id: "r2", source_entity_id: "y", target_entity_id: "z", type: "Knows", file_id: "b" }
  ],
  entity_count: 3, relation_count: 2
}

beforeEach(() => {
  installBrowserStubs()
  vi.mocked(getKnowledgeGraph).mockResolvedValue(graph)
  const file = {
    kb_id: "kb", original_object_name: "origin", markdown_object_name: "text",
    content_type: "text/plain", file_size: 10, status: "extracted" as const, error_message: null
  }
  vi.mocked(listKnowledgeFiles).mockResolvedValue([
    { ...file, file_id: "a", original_file_name: "library.txt" },
    { ...file, file_id: "b", original_file_name: "staff.txt" }
  ])
})
afterEach(() => { cleanup(); vi.resetAllMocks() })

it("keeps shared endpoints without bringing unrelated evidence into a file scope", () => {
  const scoped = projectGraph(graph, { ...allGraph, fileId: "a" })
  expect(scoped.nodes.map(node => node.entity_id)).toEqual(["x", "y"])
  expect(scoped.edges.map(edge => edge.relation_id)).toEqual(["r1"])
  expect(projectGraph(graph, { ...allGraph, entityType: "Person" }).edges).toEqual([graph.edges[1]])
  expect(projectGraph(graph, { ...allGraph, relationType: "Knows", fileId: "a" })).toEqual({ nodes: [], edges: [] })
})

it("filters by document and type locally, with a reset for empty intersections", async () => {
  render(<GraphPanel kbId="kb" />)
  fireEvent.click(await screen.findByRole("button", { name: "Filter by document" }))
  fireEvent.click(await screen.findByRole("button", { name: "library.txt" }))
  expect(screen.getByText("2 entities")).toBeTruthy()
  expect(screen.queryByRole("button", { name: "Wei" })).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: "Relation types" }))
  fireEvent.click(await screen.findByRole("button", { name: /^Knows/ }))
  fireEvent.click(await screen.findByRole("button", { name: "Reset graph" }))
  expect(screen.getByText("3 entities")).toBeTruthy()
  expect(getKnowledgeGraph).toHaveBeenCalledTimes(1)
  expect(searchKnowledgeEntities).not.toHaveBeenCalled()
})

it("opens a relationship from the canvas and checks the cited revision before showing its text", async () => {
  vi.mocked(getKnowledgeFileMarkdown).mockResolvedValue({ file_id: "a", revision: 2, generation: "g1", markdown: "Unrelated update" })
  render(<GraphPanel kbId="kb" />)
  fireEvent.keyDown(await screen.findByRole("button", { name: "Kai → Curates → Archive" }), { key: "Enter" })
  const details = screen.getByRole("complementary", { name: "Relation details" })
  expect(within(details).getByText("library.txt")).toBeTruthy()
  fireEvent.click(within(details).getByRole("button", { name: /Relation source\s*L2/ }))
  expect(await screen.findByText(/reference is no longer valid/i)).toBeTruthy()
  expect(getKnowledgeFileMarkdown).toHaveBeenCalledWith("kb", "a")
  expect(screen.queryByText("Unrelated update")).toBeNull()
})

it("centers ranked results on visible nodes without exposing unmatched IDs", async () => {
  const hit = { entity_id: "y", file_id: "b", name: "Kai", type: "Person", description: "", similarity: 0.92 }
  vi.mocked(searchKnowledgeEntities).mockResolvedValue({
    kb_id: "kb", hits: [hit, { ...hit, entity_id: "old", name: "No longer in this graph" }]
  })
  const { container } = render(<GraphPanel kbId="kb" />)
  fireEvent.change(await screen.findByRole("textbox", { name: "Search entities" }), { target: { value: "Kai" } })
  fireEvent.click(screen.getByRole("button", { name: "Search" }))
  fireEvent.click(await screen.findByRole("button", { name: "Locate Kai" }))
  expect(screen.queryByText("No longer in this graph")).toBeNull()
  expect(screen.getByRole("heading", { name: "Kai" })).toBeTruthy()
  const viewport = container.querySelector('svg[viewBox^="-"] > g')
  expect(viewport?.getAttribute("transform")).toContain("translate")
  fireEvent.click(screen.getByRole("button", { name: "Zoom in" }))
  expect(viewport?.getAttribute("transform")).toContain("scale(1.25)")
  fireEvent.click(screen.getByRole("button", { name: "Fit graph" }))
  expect(viewport?.getAttribute("transform")).not.toContain("scale(1.25)")
})
