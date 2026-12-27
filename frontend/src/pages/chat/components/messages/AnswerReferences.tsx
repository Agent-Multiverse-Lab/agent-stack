import { useId, useRef, useState } from "react"
import ReactMarkdown, { type Components, type ExtraProps } from "react-markdown"
import remarkGfm from "remark-gfm"
import { BookOpen, ChevronDown, ExternalLink } from "lucide-react"
import { listKnowledgeBases } from "@/api/knowledge"
import { SourceButton } from "@/components/common/DocumentReader"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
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

function annotations(sources: AnswerSource[], prefix: string, included: Set<number>): Components {
  function markers(node: ExtraProps["node"]) {
    return node && matches(node, sources).filter(index => included.has(index)).map((index) => (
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

type SourceKind = AnswerSource["kind"] | "all"

function groupSources(sources: AnswerSource[], kind: SourceKind, query: string, names?: Map<string, string>) {
  const term = query.trim().toLocaleLowerCase()
  const included = new Set<number>()
  const documents = new Map<string, {
    name: string
    collection?: string
    items: { source: Extract<AnswerSource, { kind: "knowledge" }>; index: number }[]
  }>()
  const pages: { source: Extract<AnswerSource, { kind: "web" }>; index: number }[] = []
  sources.forEach((source, index) => {
    if (kind !== "all" && source.kind !== kind) return
    const origin = source.kind === "web" ? source.url : names?.get(source.kbId)
    if (term && ![source.title, source.excerpt, origin].some(value => value?.toLocaleLowerCase().includes(term))) return
    // Keep the original authorized result index for both the label and the link target.
    included.add(index)
    if (source.kind === "web") {
      pages.push({ source, index })
      return
    }
    const key = JSON.stringify([source.kbId, source.fileId])
    const group = documents.get(key)
    if (group) group.items.push({ source, index })
    else documents.set(key, { name: source.title, collection: origin, items: [{ source, index }] })
  })
  return { included, documents, pages }
}

export function AnswerReferences({ content, sources }: { content: string; sources: AnswerSource[] }) {
  const { t } = useTranslation()
  const prefix = useId()
  const request = useRef(0)
  const [open, setOpen] = useState(false)
  const [access, setAccess] = useState<Map<string, string> | "loading" | "failed">(new Map())
  const [kind, setKind] = useState<SourceKind>("all")
  const [query, setQuery] = useState("")
  const visible = open ? sources.filter((source) =>
    source.kind === "web" || (access instanceof Map && access.has(source.kbId)),
  ) : []

  const { included, documents, pages } = groupSources(visible, kind, query, access instanceof Map ? access : undefined)
  const webCount = visible.filter(source => source.kind === "web").length
  const knowledgeCount = visible.length - webCount

  async function showSources(next: boolean) {
    const current = ++request.current
    setOpen(next)
    setKind("all")
    setQuery("")
    if (!next || !sources.some((source) => source.kind === "knowledge")) return
    setAccess("loading")
    try {
      const bases = await listKnowledgeBases()
      if (current === request.current) setAccess(new Map(bases.map(base => [base.kb_id, base.name])))
    } catch {
      if (current === request.current) setAccess("failed")
    }
  }

  return (
    <>
      <div className="chat-markdown max-w-none">
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={visible.length ? annotations(visible, prefix, included) : undefined}>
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
        {open && access instanceof Map && !visible.length && <p>{t("No accessible sources")}</p>}
        {visible.length > 0 && (
          <>
            <p className="my-2">{t("Numbers mark matching links and exact text in these search results.")}</p>
            {visible.length > 1 && (
              <div className="mb-2 flex flex-wrap items-center gap-1">
                {knowledgeCount > 0 && webCount > 0 && (
                  [["all", t("All Sources"), visible.length], ["knowledge", t("Knowledge sources"), knowledgeCount], ["web", t("Web sources"), webCount]] as const
                ).map(([value, label, count]) => (
                  <Button key={value} size="sm" variant={value === kind ? "secondary" : "ghost"}
                    aria-pressed={value === kind} onClick={() => setKind(value)}>{label} {count}</Button>
                ))}
                <Input className="h-8 min-w-36 flex-1 text-xs" value={query} onChange={event => setQuery(event.target.value)}
                  placeholder={t("Filter sources")} aria-label={t("Filter sources")} />
              </div>
            )}
            <div className="grid max-h-80 gap-3 overflow-auto">
              {!included.size && <p role="status" className="py-4 text-center">{t("No matching sources")}</p>}
              {documents.size > 0 && (
                <section aria-label={t("Knowledge sources")} className="grid min-w-0 gap-2">
                  <h4 className="font-medium text-foreground">{t("Knowledge sources")} ({included.size - pages.length})</h4>
                  {Array.from(documents, ([key, group]) => (
                    <div key={key} className="min-w-0 rounded-lg bg-muted/60">
                      <h5 className="flex items-center gap-2 px-3 pt-3 font-medium text-foreground">
                        <BookOpen className="size-3.5 shrink-0" />
                        <span className="truncate" title={group.name}>{group.name}</span>
                        <span className="truncate font-normal text-muted-foreground">{group.collection}</span>
                        <span className="ml-auto shrink-0">{t("{{count}} chunks", { count: group.items.length })}</span>
                      </h5>
                      <ol className="divide-y divide-border">
                        {group.items.map(({ source, index }) => (
                          <li id={`${prefix}-${index}`} key={index} value={index + 1} tabIndex={-1}
                            className="rounded-md px-3 py-2 leading-5 [overflow-wrap:anywhere] target:bg-selection focus-visible:outline-ring">
                            <div className="flex items-start gap-1">
                              <span className="text-foreground">{index + 1}.</span>
                              <p className="whitespace-pre-wrap">{source.excerpt}</p>
                            </div>
                            <SourceButton kbId={source.kbId} fileId={source.fileId} source={source.source} />
                          </li>
                        ))}
                      </ol>
                    </div>
                  ))}
                </section>
              )}
              {pages.length > 0 && (
                <section aria-label={t("Web sources")} className="grid min-w-0 gap-2">
                  <h4 className="font-medium text-foreground">{t("Web sources")} ({pages.length})</h4>
                  <ol className="grid gap-2">
                    {pages.map(({ source, index }) => (
                      <li id={`${prefix}-${index}`} key={index} value={index + 1} tabIndex={-1}
                        className="min-w-0 rounded-lg bg-muted/60 p-3 leading-5 [overflow-wrap:anywhere] target:bg-selection focus-visible:outline-ring">
                        <div className="font-medium text-foreground">
                          {index + 1}. <a href={source.url} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline">
                            {source.title} · {new URL(source.url).hostname} <ExternalLink className="inline size-3" />
                          </a>
                          {source.relevance && <span className="ml-2 text-xs text-muted-foreground">{t("Relevance {{value}}", { value: source.relevance })}</span>}
                        </div>
                        <p className="whitespace-pre-wrap">{source.excerpt}</p>
                      </li>
                    ))}
                  </ol>
                </section>
              )}
            </div>
          </>
        )}
      </div>
    </>
  )
}
