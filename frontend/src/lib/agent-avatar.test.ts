import { describe, expect, it } from "vitest"

import { getAgentAvatarUrl } from "@/lib/agent-avatar"

function decodeSvgDataUri(uri: string): string {
  const prefix = "data:image/svg+xml;charset=utf-8,"
  expect(uri.startsWith(prefix)).toBe(true)
  return decodeURIComponent(uri.slice(prefix.length))
}

describe("getAgentAvatarUrl", () => {
  it("returns deterministic non-human geometric svg data URIs", () => {
    const first = getAgentAvatarUrl("LeaderAgent")
    const second = getAgentAvatarUrl("LeaderAgent")
    const other = getAgentAvatarUrl("research-agent")

    expect(first).toBe(second)
    expect(first).not.toBe(other)

    const svg = decodeSvgDataUri(first)
    expect(svg).toContain("<svg")
    expect(svg).toContain("Landscape")
    expect(svg).not.toContain("Lorelei")
  })
})
