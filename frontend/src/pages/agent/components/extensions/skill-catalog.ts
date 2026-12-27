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
