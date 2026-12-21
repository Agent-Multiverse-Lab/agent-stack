import { ChevronDown } from "lucide-react"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import type { KnowledgeConfiguration, RetrievalSettings } from "@/api/knowledge"

interface Props {
  value: RetrievalSettings
  capabilities: KnowledgeConfiguration["capabilities"]
  onChange: (patch: RetrievalSettings) => void
}

export function RetrievalControls({ value, capabilities, onChange }: Props) {
  const mode = value.search_mode ?? "vector"
  const canMatch = capabilities?.text_match !== false
  const hasConditions = !!(value.required_terms || value.excluded_terms || value.exact_phrase)
  return <div className="grid gap-3">
    <div className="grid grid-cols-3 gap-1 rounded-lg bg-muted p-1" role="group" aria-label="检索模式">
      {([["vector", "向量"], ["keyword", "关键词"], ["hybrid", "混合"]] as const).map(([key, label]) =>
        <Button type="button" key={key} size="sm" variant="ghost" aria-pressed={key === mode}
          className="aria-pressed:bg-card aria-pressed:text-primary" disabled={key !== "vector" && capabilities?.bm25 === false}
          onClick={() => onChange({ search_mode: key })}>{label}</Button>
      )}
    </div>
    {capabilities?.bm25 === false && <p className="text-xs text-muted-foreground">当前集合缺少 BM25 索引，仅支持向量检索。</p>}
    {mode === "hybrid" && <div className="grid grid-cols-2 gap-3">
      {([["vector_weight", "向量权重", 0.7], ["bm25_weight", "BM25 权重", 0.3]] as const).map(([key, label, initial]) =>
        <Label className="grid gap-2 text-xs" key={key}>{label}
          <Input type="number" min={0} max={1} step={0.01} required value={value[key] ?? initial}
            onChange={e => onChange({ [key]: Number(e.target.value) })} />
        </Label>
      )}
      {value.vector_weight === 0 && value.bm25_weight === 0 && <p role="alert" className="col-span-2 text-xs text-destructive">至少一个权重需大于零。</p>}
    </div>}
    {!canMatch && <p className="text-xs text-muted-foreground">当前集合未启用词项和短语匹配。</p>}
    {(canMatch || hasConditions) && <Collapsible className="text-xs" defaultOpen={hasConditions}>
      <CollapsibleTrigger className="flex w-full items-center justify-between font-medium">文本条件<ChevronDown className="size-4" /></CollapsibleTrigger>
      <CollapsibleContent>
        <div className="mt-3 grid gap-2">
          {([["required_terms", "必含词"], ["excluded_terms", "排除词"], ["exact_phrase", "完整短语"]] as const).map(([key, label]) =>
            <Label className="grid gap-1.5 text-xs" key={key}>{label}
              <Input value={value[key] ?? ""} maxLength={500} placeholder={key === "exact_phrase" ? "连续出现的短语" : "用空格分隔多个词"}
                onChange={e => onChange({ [key]: e.target.value })} />
            </Label>
          )}
        </div>
      </CollapsibleContent>
    </Collapsible>}
    <Label className="flex items-center gap-2 text-xs">
      <Checkbox checked={value.highlight_results ?? true} onCheckedChange={checked => onChange({ highlight_results: checked === true })} />
      高亮匹配文字
    </Label>
  </div>
}
