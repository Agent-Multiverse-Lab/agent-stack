import { useEffect, useId, useState } from "react"

import { getAgentContext } from "@/api/agent"
import { Badge } from "@/components/ui/badge"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import type { AgentContext } from "@/types/agent"

export function AgentConfiguration({ agentId }: { agentId: string }) {
  const { t } = useTranslation()
  const id = useId()
  const [configuration, setConfiguration] = useState<AgentContext | null>(null)
  const [error, setError] = useState("")

  useEffect(() => {
    const controller = new AbortController()
    setConfiguration(null)
    setError("")
    getAgentContext(agentId, controller.signal).then((result) => {
      if (!controller.signal.aborted) setConfiguration(result)
    }).catch((cause) => {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : t("Request failed"))
    })
    return () => controller.abort()
  }, [agentId, t])

  if (error) return <p role="alert" className="text-sm text-destructive">{error}</p>
  if (!configuration) return <p role="status" className="text-sm text-muted-foreground">{t("Loading...")}</p>

  const empty = t("Not configured")
  const toolNames = configuration.tools.filter((tool): tool is string => typeof tool === "string")
  const onlyStringTools = toolNames.length === configuration.tools.length

  return (
    <div className="space-y-4">
      <section className="space-y-3" aria-labelledby={`${id}-model-heading`}>
        <h3 id={`${id}-model-heading`} className="text-xs font-medium text-muted-foreground">{t("Model and prompt")}</h3>
        <Field>
          <FieldLabel htmlFor={`${id}-model`}>{t("Agent model")}</FieldLabel>
          <Input
            id={`${id}-model`}
            value={configuration.model ? `${configuration.provider_id}:${configuration.model}` : ""}
            readOnly
            placeholder={empty}
            className="h-8 bg-muted/30 font-mono text-xs"
          />
        </Field>
        <Field>
          <FieldLabel htmlFor={`${id}-prompt`}>{t("System prompt")}</FieldLabel>
          <Textarea
            id={`${id}-prompt`}
            value={configuration.system_prompt}
            readOnly
            placeholder={empty}
            className="h-24 min-h-0 resize-none overflow-y-auto bg-muted/30 font-mono text-xs leading-relaxed field-sizing-fixed"
          />
        </Field>
      </section>

      <section className="space-y-3" aria-labelledby={`${id}-summary-heading`}>
        <h3 id={`${id}-summary-heading`} className="text-xs font-medium text-muted-foreground">{t("Context summarization")}</h3>
        <dl className="grid grid-cols-3 gap-2">
          <div className="rounded-lg bg-muted/30 px-3 py-2">
            <dt className="truncate text-[11px] text-muted-foreground">{t("Summary threshold")}</dt>
            <dd className="mt-0.5 font-mono text-xs font-medium tabular-nums">{configuration.summary_threshold} K tokens</dd>
          </div>
          <div className="rounded-lg bg-muted/30 px-3 py-2">
            <dt className="truncate text-[11px] text-muted-foreground">{t("Recent messages retained")}</dt>
            <dd className="mt-0.5 font-mono text-xs font-medium tabular-nums">{configuration.summary_keep_messages}</dd>
          </div>
          <div className="rounded-lg bg-muted/30 px-3 py-2">
            <dt className="truncate text-[11px] text-muted-foreground">{t("Tool result token limit")}</dt>
            <dd className="mt-0.5 font-mono text-xs font-medium tabular-nums">{configuration.summary_tool_result_token_limit} tokens</dd>
          </div>
        </dl>
        <Field>
          <FieldLabel htmlFor={`${id}-summary`}>{t("Summary prompt")}</FieldLabel>
          <Textarea
            id={`${id}-summary`}
            value={configuration.summary_prompt}
            readOnly
            placeholder={t("Default summary prompt")}
            className="h-20 min-h-0 resize-none overflow-y-auto bg-muted/30 font-mono text-xs leading-relaxed field-sizing-fixed"
          />
        </Field>
      </section>

      <section className="space-y-3" aria-labelledby={`${id}-tools-heading`}>
        <h3 id={`${id}-tools-heading`} className="text-xs font-medium text-muted-foreground">{t("Tools and skills")}</h3>
        <div className="space-y-1.5">
          <p className="text-xs text-muted-foreground">{t("Configured tools")}</p>
          {configuration.tools.length === 0 ? (
            <p className="text-xs text-muted-foreground">{empty}</p>
          ) : onlyStringTools ? (
            <div className="flex max-h-28 flex-wrap gap-1.5 overflow-y-auto">
              {toolNames.map((tool, index) => (
                <Badge key={`${tool}-${index}`} variant="secondary" className="rounded-md font-mono text-[11px] font-normal">
                  {tool}
                </Badge>
              ))}
            </div>
          ) : (
            <div className="max-h-28 overflow-y-auto rounded-lg bg-muted/30 p-3">
              <pre className="whitespace-pre-wrap break-all font-mono text-xs">{JSON.stringify(configuration.tools, null, 2)}</pre>
            </div>
          )}
        </div>
        <div className="space-y-1.5">
          <p className="text-xs text-muted-foreground">{t("Assigned skills")}</p>
          <div className="flex max-h-28 flex-wrap gap-1.5 overflow-y-auto">
            {configuration.skills.length ? configuration.skills.map((slug) => (
              <Badge key={slug} variant="secondary" className="rounded-md font-mono text-[11px] font-normal">
                {slug}
              </Badge>
            )) : <span className="text-xs text-muted-foreground">{empty}</span>}
          </div>
        </div>
        <div className="space-y-1.5">
          <p className="text-xs text-muted-foreground">{t("MCP servers")}</p>
          <div className="flex max-h-28 flex-wrap gap-1.5 overflow-y-auto">
            {configuration.mcps.length ? (
              configuration.mcps.map((server, index) => (
                <Badge
                  key={`${server}-${index}`}
                  variant="outline"
                  className="h-auto max-w-full whitespace-normal break-all rounded-md font-mono text-[11px] font-normal"
                >
                  {server}
                </Badge>
              ))
            ) : (
              <p className="text-xs text-muted-foreground">{t("All configured servers")}</p>
            )}
          </div>
        </div>
      </section>
    </div>
  )
}
