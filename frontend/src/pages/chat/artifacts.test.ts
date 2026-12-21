import { describe, expect, it } from "vitest"

import {
  artifactStatus,
  buildArtifactItems,
  extractArtifactsFromMessages,
  normalizeArtifacts,
  parseArtifactArguments,
} from "@/pages/chat/artifacts"
import type { ChatMessage } from "@/pages/chat/types"

const toolMessage = (event: Record<string, unknown>): ChatMessage => ({
  type: "ai",
  payload: { type: "tool", event: { type: "tool_call", ...event } },
})

describe("artifact helpers", () => {
  it("normalizes paths and parses streamed arguments", () => {
    expect(normalizeArtifacts(["/home/user/workspace/outputs/a.md", "", " /home/user/workspace/outputs/a.md ", "/x"])).toEqual([
      "/home/user/workspace/outputs/a.md",
      "/x",
    ])
    expect(parseArtifactArguments('{"filepaths":["/home/user/workspace/outputs/a.md"]}')).toEqual([
      "/home/user/workspace/outputs/a.md",
    ])
    expect(parseArtifactArguments("not-json")).toEqual([])
  })

  it("maps tool status to artifact status", () => {
    expect(artifactStatus("running")).toBe("generating")
    expect(artifactStatus("completed")).toBe("generated")
    expect(artifactStatus("error")).toBe("failed")
    expect(artifactStatus("cancelled")).toBe("failed")
  })

  it("extracts present_artifacts calls and keeps the latest status", () => {
    const messages = [
      toolMessage({
        name: "present_artifacts",
        args: { filepaths: ["/home/user/workspace/outputs/a.md"] },
        status: "running",
        thread_id: "thread-1",
      }),
      toolMessage({
        name: "present_artifacts",
        args: '{"filepaths":["/home/user/workspace/outputs/a.md","/home/user/workspace/outputs/b.png"]}',
        status: "completed",
        thread_id: "thread-1",
      }),
      toolMessage({
        name: "other_tool",
        args: { filepaths: ["/home/user/workspace/outputs/ignored.md"] },
        status: "completed",
      }),
    ]
    expect(extractArtifactsFromMessages(messages, "thread-1")).toEqual([
      { path: "/home/user/workspace/outputs/a.md", name: "a.md", status: "generated" },
      { path: "/home/user/workspace/outputs/b.png", name: "b.png", status: "generated" },
    ])
    expect(buildArtifactItems([
      { path: "/home/user/workspace/a", name: "a", status: "generated" },
      { path: "/home/user/workspace/b", name: "b", status: "generated" },
    ]).map((item) => item.path)).toEqual(["/home/user/workspace/b", "/home/user/workspace/a"])
  })
})
