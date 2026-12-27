import { JSON_SCHEMA, load } from "js-yaml"

import researchBrief from "./catalog/am-research-brief.md?raw"
import sourceAudit from "./catalog/am-source-audit.md?raw"
import meetingActions from "./catalog/am-meeting-actions.md?raw"
import writingReview from "./catalog/am-writing-review.md?raw"
import skillAuthor from "./catalog/am-skill-author.md?raw"
import skillReview from "./catalog/am-skill-review.md?raw"

function entry(title: string, content: string) {
  const header = /^---\r?\n([\s\S]+?)\r?\n---\r?\n/.exec(content)
  const data = header && load(header[1], { schema: JSON_SCHEMA })
  if (!data || typeof data !== "object" || !("name" in data) || typeof data.name !== "string"
    || !validInstallationName(data.name) || header?.[1].split(/\r?\n/, 1)[0] !== "name: " + data.name
    || !("description" in data) || typeof data.description !== "string") {
    throw new Error(`Invalid bundled skill manifest: ${title}`)
  }
  return { slug: data.name, title, description: data.description, content }
}

// Only repository-owned Markdown files can be offered for installation here.
export const skillSuites = [
  {
    title: "Research and sources",
    description: "Summarize findings and verify claims against the original material.",
    entries: [entry("Research brief", researchBrief), entry("Source audit", sourceAudit)],
  },
  {
    title: "Documents and meetings",
    description: "Turn notes into action items and polish drafts for their readers.",
    entries: [entry("Meeting actions", meetingActions), entry("Writing review", writingReview)],
  },
  {
    title: "Skill development",
    description: "Write reusable instructions and check packages before installation.",
    entries: [entry("Skill authoring", skillAuthor), entry("Skill review", skillReview)],
  },
]

export type SkillSuite = (typeof skillSuites)[number]
type Entry = SkillSuite["entries"][number]

export function validInstallationName(value: string) {
  return value.length <= 64 && /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(value)
}

// Only bundled packages may be rebuilt. Never infer their origin from an uploaded filename.
export class BundledSkillFile extends File {
  readonly entry: Entry
  readonly slug: string

  constructor(entry: Entry, slug = entry.slug) {
    if (!validInstallationName(slug)) throw new Error("Invalid installation name")
    // Quote numeric or boolean-like names so the server always receives a YAML string.
    const content = slug === entry.slug ? entry.content
      : entry.content.replace(/^(---\r?\nname: )[a-z0-9-]+(?=\r?\n)/, "$1" + JSON.stringify(slug))
    super([content], slug + ".md", { type: "text/markdown" })
    this.entry = entry
    this.slug = slug
  }
}
