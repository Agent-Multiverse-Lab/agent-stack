import { useEffect, useState } from "react"
import { MessageSquare } from "lucide-react"

import { listThreads, type ThreadMetadataResponse } from "@/api/thread"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { useTranslation } from "@/i18n"

export function ScheduleSessionPicker({ onSelect }: { onSelect: (item: ThreadMetadataResponse) => void }) {
  const { t } = useTranslation()
  const [query, setQuery] = useState("")
  const [cursor, setCursor] = useState<string>()
  const [next, setNext] = useState<string | null>(null)
  const [items, setItems] = useState<ThreadMetadataResponse[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    let active = true
    setLoading(true)
    setError("")
    const timer = window.setTimeout(() => {
      listThreads({ query: query.trim(), cursor, limit: 20 }).then((page) => {
        if (!active) return
        setItems((previous) => cursor ? [...previous, ...page.items] : page.items)
        setNext(page.next_cursor)
      }).catch((cause: unknown) => {
        if (active) setError(cause instanceof Error ? cause.message : t("Request failed"))
      }).finally(() => { if (active) setLoading(false) })
    }, query && !cursor ? 200 : 0)
    return () => { active = false; window.clearTimeout(timer) }
  }, [query, cursor, retry, t])

  return (
    <div className="grid min-w-0 gap-1">
      <Input aria-label={t("Search sessions")} placeholder={t("Search sessions")} maxLength={255}
        value={query} onChange={(event) => {
          setQuery(event.target.value)
          setItems([])
          setCursor(undefined)
          setNext(null)
        }} />
      <div className="max-h-32 min-w-0 overflow-y-auto text-xs text-muted-foreground" aria-busy={loading}>
        {items.map((item) => (
          <Button type="button" variant="ghost" key={item.thread_id} onClick={() => onSelect(item)}
            className="w-full justify-start px-2">
            <MessageSquare aria-hidden />
            <span className="truncate">{item.title || t("Untitled Session")}</span>
            <span className="ml-auto max-w-1/3 truncate text-xs text-muted-foreground">{item.agent_id}</span>
          </Button>
        ))}
        {loading ? <p role="status">{t("Loading…")}</p>
          : error ? <p role="alert" className="text-destructive">{error}
            <Button type="button" variant="ghost" onClick={() => setRetry((value) => value + 1)}>{t("Retry")}</Button>
          </p> : !items.length ? <p>{t("No matching session titles found.")}</p>
            : next && <Button type="button" variant="link" size="sm" onClick={() => setCursor(next)}>{t("Load more sessions")}</Button>}
      </div>
    </div>
  )
}
