import { useId, useRef, useState } from "react"
import ReactMarkdown, { type Components, type ExtraProps } from "react-markdown"
import remarkGfm from "remark-gfm"
import { BookOpen, ChevronDown, ExternalLink } from "lucide-react"
import { listKnowledgeBases } from "@/api/knowledge"
import { SourceButton } from "@/components/common/DocumentReader"
import { Button } from "@/components/ui/button"
import { TableCell } from "@/components/ui/table"
import { useTranslation } from "@/i18n"
import { webUrl, type AnswerSource } from "../../answer-sources"

type Element = NonNullable<ExtraProps["node"]>

// Use Markdown's parsed links and prose. A guessed number alone cannot identify a hit
// across multiple searches, and code samples must not be marked as evidence.
function matches(node: Element, sources: AnswerSource[]) {
  const links = new Set<string>()
  function prose(element: Element): string {
    return element.children.map((child) => {
      if (child.type === "text") return child.value
      if (child.type !== "element") return "\n"
      if (child.tagName === "a") {
        const url = webUrl(child.properties.href)
        if (url) links.add(url)
        return "\n"
      }
      return ["em", "strong", "del"].includes(child.tagName) ? prose(child) : "\n"
    }).join("")
  }
  const content = prose(node)
  const excerpts = [
    ...content.split(/[。！？!?\n]|\.\s|\.$/u),
    ...Array.from(content.matchAll(/[“「"]([^”」"\n]+)[”」"]/gu), (match) => match[1]),
  ].map((sentence) => sentence.trim()).filter((sentence) => sentence.length >= 8)
  return sources.flatMap((source, i) =>
    (source.kind === "web" && links.has(source.url)) ||
    excerpts.some((excerpt) => source.excerpt.includes(excerpt)) ? [i] : [],
  )
}

function annotations(sources: AnswerSource[], prefix: string): Components {
  function markers(node: ExtraProps["node"]) {
    return node && matches(node, sources).map((index) => (
      <sup key={index} className="ml-1">
        <a
          className="rounded bg-muted px-1 text-xs text-primary focus-visible:outline-ring"
          title={sources[index].title}
          aria-label={`${index + 1}. ${sources[index].title}`}
          href={`#${prefix}-${index}`}
        >
          {index + 1}
        </a>
      </sup>
    ))
  }
  return {
    p: ({ node, children, ...props }) => <p {...props}>{children}{markers(node)}</p>,
    li: ({ node, children, ...props }) => <li {...props}>{children}{markers(node)}</li>,
    td: ({ node, children, ...props }) => <TableCell {...props}>{children}{markers(node)}</TableCell>,
  }
}

export function AnswerReferences({ content, sources }: { content: string; sources: AnswerSource[] }) {
  const { t } = useTranslation()
  const prefix = useId()
  const request = useRef(0)
  const [open, setOpen] = useState(false)
  const [access, setAccess] = useState<Set<string> | "loading" | "failed">(new Set())
  const visible = open ? sources.filter((source) =>
    source.kind === "web" || (access instanceof Set && access.has(source.kbId)),
  ) : []

  async function showSources(next: boolean) {
    const current = ++request.current
    setOpen(next)
    if (!next || !sources.some((source) => source.kind === "knowledge")) return
    setAccess("loading")
    try {
      const bases = await listKnowledgeBases()
      if (current === request.current) setAccess(new Set(bases.map((base) => base.kb_id)))
    } catch {
      if (current === request.current) setAccess("failed")
    }
  }

  return (
    <>
      <div className="chat-markdown max-w-none">
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={visible.length ? annotations(visible, prefix) : undefined}>
          {content}
        </ReactMarkdown>
      </div>
      <Button
        variant="ghost" size="sm" aria-expanded={open} aria-controls={prefix}
        className="mt-2 text-xs text-muted-foreground"
        onClick={() => void showSources(!open)}
      >
        <BookOpen />
        {t(open ? "Hide answer sources" : "Show answer sources")}
        <ChevronDown className={open ? "rotate-180" : undefined} />
      </Button>
      <div hidden={!open} id={prefix} className="mt-2 text-xs text-muted-foreground">
        {open && access === "loading" && <p role="status">{t("Loading knowledge bases")}</p>}
        {open && access === "failed" && (
          <div role="alert">
            {t("Could not verify knowledge access")}
            <Button variant="ghost" size="sm" onClick={() => void showSources(true)}>{t("Retry")}</Button>
          </div>
        )}
        {open && access instanceof Set && !visible.length && <p>{t("No accessible sources")}</p>}
        {visible.length > 0 && (
          <>
            <p className="my-2">{t("Numbers mark matching links and exact text in these search results.")}</p>
            <ol className="grid max-h-80 gap-2 overflow-auto">
              {visible.map((source, index) => (
                <li
                  id={`${prefix}-${index}`} key={index} tabIndex={-1}
                  className="min-w-0 rounded-lg bg-muted/60 p-3 leading-5 [overflow-wrap:anywhere] target:bg-selection focus-visible:outline-ring"
                >
                  <div className="font-medium text-foreground">
                    {index + 1}. {source.kind === "web" ? (
                      <a href={source.url} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline">
                        {source.title} · {new URL(source.url).hostname} <ExternalLink className="inline size-3" />
                      </a>
                    ) : source.title}
                  </div>
                  {source.kind === "web" && source.relevance && (
                    <span className="text-muted-foreground">{t("Relevance {{value}}", { value: source.relevance })}</span>
                  )}
                  <p className="whitespace-pre-wrap">{source.excerpt}</p>
                  {source.kind === "knowledge" && (
                    <SourceButton kbId={source.kbId} fileId={source.fileId} source={source.source} />
                  )}
                </li>
              ))}
            </ol>
          </>
        )}
      </div>
    </>
  )
}
