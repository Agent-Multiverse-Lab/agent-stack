import { useEffect, useState } from "react"
import { RefreshCw, Search, Wrench, X } from "lucide-react"

import { listTools, type ToolCatalogItem } from "@/api/tool"
import { Button } from "@/components/ui/button"
import { Empty, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@/components/ui/input-group"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import { cn } from "@/lib/utils"
import { ToolCatalogCard } from "./ToolCatalogCard"

export function ToolCatalog() {
  const { t } = useTranslation()
  const [tools, setTools] = useState<ToolCatalogItem[]>([])
  const [search, setSearch] = useState("")
  const [category, setCategory] = useState("")
  const [reload, setReload] = useState(0)
  const [isLoading, setIsLoading] = useState(true)
  const [hasError, setHasError] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setIsLoading(true)
    setHasError(false)
    listTools(signal).then((items) => {
      if (signal.aborted) return
      setTools(items)
      setCategory((current) => items.some((item) => item.category === current) ? current : "")
    }).catch(() => {
      if (!signal.aborted) setHasError(true)
    }).finally(() => {
      if (!signal.aborted) setIsLoading(false)
    })
    return () => controller.abort()
  }, [reload])

  const refresh = () => setReload((version) => version + 1)
  const labels = new Map([
    ["", t("All categories")],
    ["builtin", t("Built-in tools")],
    ["knowledge", t("Knowledge")],
    ["collaboration", t("Collaboration tools")],
  ])
  const categoryLabel = (value: string) => labels.get(value) ?? value
  const registered = new Set(tools.map((tool) => tool.category))
  const categories = [...new Set([...labels.keys(), ...registered])].filter((key) => !key || registered.has(key))
  const query = search.trim().toLowerCase()
  const results = tools.filter((tool) =>
    (!category || tool.category === category) &&
    [tool.name, tool.slug, tool.description, tool.config_guide, ...tool.tags]
      .some((value) => value.toLowerCase().includes(query))
  ).sort((a, b) => categories.indexOf(a.category) - categories.indexOf(b.category))

  return (
    <section aria-label={t("Tools")} className="space-y-4">
      <div className="flex items-center gap-2">
        <InputGroup className="max-w-[280px] flex-1">
          <InputGroupAddon><Search className="size-3.5" aria-hidden /></InputGroupAddon>
          <InputGroupInput
            aria-label={t("Search tools")}
            placeholder={t("Search tools")}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
          {search && (
            <InputGroupAddon align="inline-end">
              <InputGroupButton size="icon-xs" aria-label={t("Clear search")} onClick={() => setSearch("")}>
                <X aria-hidden />
              </InputGroupButton>
            </InputGroupAddon>
          )}
        </InputGroup>
        <Select value={category} onValueChange={(value) => setCategory(value ?? "")}>
          <SelectTrigger aria-label={t("Category")} className="max-w-[40%] sm:min-w-32">
            <SelectValue className="truncate">{categoryLabel(category)}</SelectValue>
          </SelectTrigger>
          <SelectContent>
            {categories.map((value) => (
              <SelectItem key={value} value={value}>{categoryLabel(value)}</SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button className="ml-auto" variant="outline" size="icon" aria-label={t("Refresh tools")}
          disabled={isLoading} onClick={refresh}>
          <RefreshCw className={cn("size-3.5", isLoading && "animate-spin motion-reduce:animate-none")} aria-hidden />
        </Button>
      </div>

      {isLoading ? (
        <div role="status" className="flex min-h-60 items-center justify-center gap-2 text-sm text-muted-foreground">
          <Spinner aria-hidden className="size-5 motion-reduce:animate-none" />
          {t("Loading...")}
        </div>
      ) : hasError ? (
        <div role="alert" className="flex min-h-60 flex-col items-center justify-center gap-3 text-sm">
          {t("Failed to load tools")}
          <Button variant="outline" onClick={refresh}>{t("Retry")}</Button>
        </div>
      ) : results.length ? (
        <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,320px),1fr))] gap-4">
          {results.map((tool) => (
            <li key={tool.slug} className="min-w-0">
              <ToolCatalogCard tool={tool} categoryLabel={categoryLabel(tool.category)} />
            </li>
          ))}
        </ul>
      ) : (
        <Empty className="min-h-60">
          <EmptyMedia><Wrench aria-hidden /></EmptyMedia>
          <EmptyTitle>{t(tools.length ? "No matching tools" : "No tools registered")}</EmptyTitle>
          {!!tools.length && (
            <Button variant="outline" onClick={() => { setSearch(""); setCategory("") }}>
              {t("Clear filters")}
            </Button>
          )}
        </Empty>
      )}
    </section>
  )
}
