import { describe, expect, it } from "vitest"

import {
  expandMentionDeletionRange,
  findActiveMentionQuery,
  formatMentionItem,
  getMentionDisplayLabel,
  parseMentionText,
  replaceRawRange,
  splitTextByQuery,
} from "./mentions"

describe("chat mentions", () => {
  it("round-trips quoted titles and keeps equally named sessions distinct", () => {
    const label = '会议 "A" \\ 备忘'
    const first = formatMentionItem({ type: "session", value: "t1", label })
    const second = formatMentionItem({ type: "session", value: "t2", label })
    const text = "📌 " + first + " 和 " + second
    const mentions = parseMentionText(text).filter((part) => part.kind === "mention")

    expect(mentions.map((part) => part.value)).toEqual(["t1 " + label, "t2 " + label])
    for (const part of mentions) {
      expect(getMentionDisplayLabel(part.type, part.value)).toBe(label)
      expect(text.slice(part.start, part.end)).toBe(part.raw)
    }
  })

  it.each(["/workspace/新 项目", "/workspace/新 项目/"])("keeps exactly one directory marker for %s", (value) => {
    const raw = formatMentionItem({ type: "file", value, label: "新 项目", isDir: true })
    expect(raw).toBe('@file:"/workspace/新 项目/"')
    expect(getMentionDisplayLabel("file", "/workspace/新 项目/")).toBe("新 项目")
  })

  it("only replaces the active query before the caret, leaving existing chips intact", () => {
    const text = '@session:"t1 team @old" @新 后文'
    const caret = text.indexOf(" 后文")
    expect(findActiveMentionQuery(text, text.indexOf("old") + 2)).toBeNull()
    const query = findActiveMentionQuery(text, caret)
    expect(query).toEqual({ query: "新", start: text.indexOf("@新"), end: caret })
    expect(replaceRawRange(text, query!.start, query!.end, "@skill:new")).toBe('@session:"t1 team @old" @skill:new 后文')
  })

  it("expands a partial selection across two mentions without eating adjacent text", () => {
    const text = '前 @session:"s1 月报" 与 @file:/workspace/a 后'
    const start = text.indexOf("@session")
    const end = text.indexOf(" 后")
    expect(expandMentionDeletionRange(text, text.indexOf("月报"), end - 1)).toEqual({ start, end })
    expect(expandMentionDeletionRange(text, start, start, "backward")).toBeNull()
    expect(expandMentionDeletionRange(text, end, end, "backward")).toEqual({ start: text.indexOf("@file"), end })
    expect(expandMentionDeletionRange(text, end - 1, end - 1, "forward")).toEqual({ start: text.indexOf("@file"), end: end + 1 })
  })

  it("highlights literal query punctuation and preserves original casing", () => {
    expect(splitTextByQuery("C++ and c++", "c++")).toEqual([
      { text: "C++", isMatch: true },
      { text: " and ", isMatch: false },
      { text: "c++", isMatch: true },
    ])
  })
})
