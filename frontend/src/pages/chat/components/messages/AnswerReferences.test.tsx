import { afterEach, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { getKnowledgeFileMarkdown, listKnowledgeBases } from "@/api/knowledge"
import type { ChatMessage } from "../../types"
import { AgentSessionMessages } from "../AgentSessionMessages"

vi.mock("@/api/knowledge", () => ({
  listKnowledgeBases: vi.fn(),
  getKnowledgeFileMarkdown: vi.fn(),
}))

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
})

const props = { currentRunId: null, threadId: "thread", active: false, waiting: false, status: null }
const run = { run_id: "run", turn_id: "turn", status: "completed" }
const show = /Show answer sources|查看回答来源/
const result = { title: "Web page", url: "https://example.org/page", content: "The evidence is here." }
const knowledge = {
  kb_id: "kb",
  hits: [{
    file_id: "file", file_name: "Guide.pdf", chunk_id: "file:3",
    content: "Introduction. Documents are versioned. More details.",
    source: { start_line: 2, end_line: 2, revision: 4, generation: "g" },
  }],
}
function tool(output: unknown, overrides: Record<string, unknown> = {}): ChatMessage {
  return { type: "ai", payload: { type: "tool", event: {
    run, type: "tool_call", name: "web_search", status: "completed", output, ...overrides,
  } } }
}
function answer(content: string, overrides: Record<string, unknown> = {}): ChatMessage {
  return { type: "ai", payload: { type: "text", event: { run, content, ...overrides } } }
}

it("keeps web snippets and scores attached to the same reference number", () => {
  render(<AgentSessionMessages {...props} messages={[
    tool({ results: [{ ...result, content: undefined, snippet: "Snippets are evidence.", score: 0.89, score_max: 1 }] }),
    answer("Snippets are evidence."),
  ]} />)
  fireEvent.click(screen.getByRole("button", { name: show }))
  expect(screen.getByText(/0\.89 \/ 1$/)).toBeTruthy()
  expect(screen.getByRole("link", { name: "1. Web page" })).toBeTruthy()
})

it("marks explicit links and exact prose, preserves code and deduplicates repeated results", () => {
  const { container } = render(<AgentSessionMessages {...props} messages={[
    tool({ content: JSON.stringify({ results: [result, { ...result, url: "javascript:alert(1)" }] }) }),
    tool(result, { name: "web_fetch" }),
    answer("[Details](https://example.org/page)\n\nThe evidence is here.\n\n`The evidence is here.`\n\nUnrelated [1]."),
  ]} />)
  expect(screen.queryByText(result.title)).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: show }))
  const link = screen.getByRole("link", { name: /Web page · example.org/ })
  expect(link.getAttribute("href")).toBe(result.url)
  expect(link.getAttribute("rel")).toContain("noreferrer")
  const markers = screen.getAllByRole("link", { name: "1. Web page" })
  expect(markers).toHaveLength(2)
  expect(markers[0].getAttribute("href")).toBe("#" + link.closest("li")?.id)
  expect(container.querySelector("code")?.textContent).toBe("The evidence is here.")
  expect(listKnowledgeBases).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole("button", { name: /Hide answer sources|收起回答来源/ }))
  expect(screen.queryByRole("link", { name: "1. Web page" })).toBeNull()
})

it("only surfaces successful results from the same thread and turn, including a resumed run", () => {
  const output = { results: [result] }
  const previous = { ...run, run_id: "old", status: "interrupted" }
  const messages = [
    tool(output, { run: { ...previous, turn_id: "other" } }),
    tool(output, { thread_id: "child" }),
    tool(output, { name: "read_file" }),
    tool(output, { status: "error" }),
    tool({ ...output, error: "denied" }),
    tool({ results: [{ ...result, url: "https://user:password@example.org" }] }),
    tool("malformed"),
    answer("The evidence is here."),
  ]
  const view = render(<AgentSessionMessages {...props} messages={messages} />)
  expect(screen.queryByRole("button", { name: show })).toBeNull()
  view.rerender(<AgentSessionMessages {...props} messages={[
    tool(output, { run: previous }), answer("The evidence is here."),
  ]} />)
  fireEvent.click(screen.getByRole("button", { name: show }))
  expect(screen.getByRole("link", { name: "1. Web page" })).toBeTruthy()
})

it("marks a quoted table cell and a list item without using results from other runs", () => {
  const messages = [
    tool({ results: [{ ...result, url: "https://other.org", title: "Other page" }] }, {
      run: { ...run, run_id: "old", turn_id: null },
    }),
    tool({ artifact: { structured_content: { results: [result] } } }),
    answer("- A quote: “The evidence is here.”\n\n| Claim |\n| --- |\n| The evidence is here. |"),
  ]
  render(<AgentSessionMessages {...props} messages={messages} />)
  fireEvent.click(screen.getByRole("button", { name: show }))
  expect(screen.getAllByRole("link", { name: "1. Web page" })).toHaveLength(2)
  expect(screen.queryByText(/Other page/)).toBeNull()
})

it("waits for the live run to complete before adding sources", () => {
  const stream = { run: null, run_id: "live", thread_id: "thread" }
  const messages = [tool({ results: [result] }, stream), answer("The evidence is here.", stream)]
  const live = { ...props, messages, currentRunId: "live" }
  const view = render(<AgentSessionMessages {...live} status="running" active />)
  expect(screen.queryByRole("button", { name: show })).toBeNull()
  view.rerender(<AgentSessionMessages {...live} status="cancelled" />)
  expect(screen.queryByRole("button", { name: show })).toBeNull()
  view.rerender(<AgentSessionMessages {...live} status="completed" />)
  expect(screen.getByRole("button", { name: show })).toBeTruthy()
})

it("checks visibility on each open and does not show revoked knowledge hits", async () => {
  vi.mocked(listKnowledgeBases)
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce([{ kb_id: "kb", name: "Docs", description: "", status: "ready" }])
    .mockResolvedValueOnce([])
  render(<AgentSessionMessages {...props} messages={[
    tool({ content: [{ type: "text", text: JSON.stringify(knowledge) }] }, { name: "knowledge_search" }),
    answer("Documents are versioned."),
  ]} />)
  fireEvent.click(screen.getByRole("button", { name: show }))
  expect(await screen.findByRole("alert")).toBeTruthy()
  expect(screen.queryByText(/Guide.pdf/)).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: /Retry|重试/ }))
  expect(await screen.findByRole("link", { name: "1. Guide.pdf" })).toBeTruthy()
  expect(screen.getByText(knowledge.hits[0].content)).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: /Hide answer sources|收起回答来源/ }))
  fireEvent.click(screen.getByRole("button", { name: show }))
  expect(await screen.findByText(/No accessible sources|没有可查看的来源/)).toBeTruthy()
  expect(screen.queryByText(knowledge.hits[0].content)).toBeNull()
})

it("opens the knowledge document at its cited revision and rejects stale content", async () => {
  vi.mocked(listKnowledgeBases).mockResolvedValue([{ kb_id: "kb", name: "Docs", description: "", status: "ready" }])
  vi.mocked(getKnowledgeFileMarkdown).mockResolvedValue({ file_id: "file", revision: 5, markdown: "Changed", generation: "g" })
  render(<AgentSessionMessages {...props} messages={[
    tool(knowledge, { name: "knowledge_search" }), answer("Documents are versioned."),
  ]} />)
  fireEvent.click(screen.getByRole("button", { name: show }))
  fireEvent.click(await screen.findByRole("button", { name: /L2/ }))
  expect(await screen.findByText(/reference is no longer valid|引用已失效/i)).toBeTruthy()
  expect(getKnowledgeFileMarkdown).toHaveBeenCalledWith("kb", "file")
  expect(screen.queryByText("Changed")).toBeNull()
})

it("groups accessible chunks by collection and document, keeping citation targets stable across filters", async () => {
  vi.mocked(listKnowledgeBases).mockResolvedValue([
    { kb_id: "kb", name: "Books", description: "", status: "ready" },
    { kb_id: "other", name: "Archive", description: "", status: "ready" }
  ])
  const sibling = { ...knowledge.hits[0], content: "Documents are timestamped.", chunk_id: "file:4" }
  const older = { ...knowledge.hits[0], content: "Previous editions." }
  render(<AgentSessionMessages {...props} messages={[
    tool({ results: [{ title: result.title, url: result.url, snippet: result.content, score: 0 }] }),
    tool({ ...knowledge, hits: [...knowledge.hits, sibling] }, { name: "knowledge_search" }),
    tool({ kb_id: "other", hits: [older] }, { name: "knowledge_search" }),
    tool({ kb_id: "denied", hits: [{ ...older, content: "Private details." }] }, { name: "knowledge_search" }),
    answer("Documents are timestamped. Previous editions. The evidence is here."),
  ]} />)
  fireEvent.click(screen.getByRole("button", { name: show }))
  const marker = await screen.findByRole("link", { name: "3. Guide.pdf" })
  const href = marker.getAttribute("href")
  expect(href).toBe("#" + screen.getByText(sibling.content).closest("li")?.id)
  expect(screen.getByText("2 chunks")).toBeTruthy()
  expect(screen.getByText("Archive")).toBeTruthy()
  expect(screen.queryByText("Private details.")).toBeNull()
  expect(screen.getByText("Relevance 0.00")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Knowledge sources 3" }))
  expect(screen.queryByRole("link", { name: "1. Web page" })).toBeNull()
  const filter = screen.getByRole("textbox", { name: "Filter sources" })
  fireEvent.change(filter, { target: { value: "TIMESTAMPED" } })
  expect(screen.getByRole("link", { name: "3. Guide.pdf" }).getAttribute("href")).toBe(href)
  expect(screen.queryByText("Archive")).toBeNull()
  fireEvent.change(filter, { target: { value: "private" } })
  expect(screen.getByText("No matching sources")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Web sources 1" }))
  fireEvent.change(filter, { target: { value: "example.org" } })
  expect(screen.getByRole("link", { name: "1. Web page" }).getAttribute("href"))
    .toBe("#" + screen.getByRole("link", { name: /Web page · example.org/ }).closest("li")?.id)
  expect(screen.queryByRole("link", { name: "3. Guide.pdf" })).toBeNull()
  expect(listKnowledgeBases).toHaveBeenCalledTimes(1)
})
