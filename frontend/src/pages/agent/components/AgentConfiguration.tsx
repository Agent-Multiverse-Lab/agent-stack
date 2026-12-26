import { useEffect, useId, useState } from "react"

import { getAgentContext } from "@/api/agent"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"
import type { AgentContext } from "@/types/agent"

export function AgentConfiguration({ agentId }: { agentId: string }) {
  const { t } = useTranslation()
  const id = useId()
  const [configuration, setConfiguration] = useState<AgentContext | null>(null)
  const [error, setError] = useState("")
  const [reloadKey, setReloadKey] = useState(0)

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
  }, [agentId, reloadKey, t])

  if (error) {
    return (
      <div
        role="alert"
        className="flex items-center justify-between gap-3 rounded-lg border border-destructive-border bg-destructive-muted px-3.5 py-2.5 text-sm text-destructive"
      >
        <p className="min-w-0 flex-1 break-words">{error}</p>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => setReloadKey((value) => value + 1)}
        >
          {t("Retry")}
        </Button>
      </div>
    )
  }

  if (!configuration) {
    return (
      <div role="status" className="flex items-center gap-2 py-2 text-sm text-muted-foreground">
        <Spinner aria-hidden="true" className="size-4 motion-reduce:animate-none" />
        <span>{t("Loading...")}</span>
      </div>
    )
  }

  const empty = t("Not configured")
  const modelDisplay = configuration.model
    ? configuration.provider_id
      ? `${configuration.provider_id}:${configuration.model}`
      : configuration.model
    : ""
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
            value={modelDisplay}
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
            <dt className="truncate text-[11px] text-muted-foreground" title={t("Summary threshold")}>{t("Summary threshold")}</dt>
            <dd className="mt-0.5 font-mono text-xs font-medium tabular-nums">{configuration.summary_threshold} K tokens</dd>
          </div>
          <div className="rounded-lg bg-muted/30 px-3 py-2">
            <dt className="truncate text-[11px] text-muted-foreground" title={t("Recent messages retained")}>{t("Recent messages retained")}</dt>
            <dd className="mt-0.5 font-mono text-xs font-medium tabular-nums">{configuration.summary_keep_messages}</dd>
          </div>
          <div className="rounded-lg bg-muted/30 px-3 py-2">
            <dt className="truncate text-[11px] text-muted-foreground" title={t("Tool result token limit")}>{t("Tool result token limit")}</dt>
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
