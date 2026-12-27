import { useEffect, useId, useState } from "react"
import { ExternalLink } from "lucide-react"
import { Link } from "react-router"

import { getAgentContext } from "@/api/agent"
import { Badge } from "@/components/ui/badge"
import { Button, buttonVariants } from "@/components/ui/button"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { useAuth } from "@/context/AuthContext"
import { useTranslation } from "@/i18n"
import type { AgentContext } from "@/types/agent"
import { AgentModelEditor } from "./AgentModelEditor"
import { AgentPromptEditor } from "./AgentPromptEditor"
import { AgentSummaryEditor } from "./AgentSummaryEditor"

type AgentConfigurationProps = {
  agentId: string
  section: "basic" | "model" | "summary" | "tools" | "skills"
}

export function AgentConfiguration({ agentId, section }: AgentConfigurationProps) {
  const { t } = useTranslation()
  const { user } = useAuth()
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

  if (section === "basic") return null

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
  if (section === "model") {
    const modelDisplay = configuration.model
      ? [configuration.provider_id, configuration.model].filter(Boolean).join(":")
      : ""
    return (
      <section className="space-y-4" aria-label={t("Model and prompt")}>
        <Field>
          <div className="flex items-center justify-between gap-2">
            <FieldLabel htmlFor={`${id}-model`}>{t("Agent model")}</FieldLabel>
            {user?.is_admin && (
              <AgentModelEditor
                agentId={agentId}
                value={modelDisplay}
                onChange={(provider_id, model) => setConfiguration({ ...configuration, provider_id, model })}
              />
            )}
          </div>
          <Input
            id={`${id}-model`}
            value={modelDisplay}
            readOnly
            placeholder={empty}
            className="bg-muted font-mono text-xs"
          />
          <p className="text-xs leading-relaxed text-muted-foreground">
            {t("This model applies when a collaboration selects this agent without a saved model. It leaves regular chats unchanged.")}
          </p>
        </Field>
        <Field>
          <div className="flex items-center justify-between gap-2">
            <FieldLabel htmlFor={`${id}-prompt`}>{t("System prompt")}</FieldLabel>
            {user?.is_admin && (
              <AgentPromptEditor
                agentId={agentId}
                value={configuration.system_prompt}
                onChange={(prompt) => setConfiguration({ ...configuration, system_prompt: prompt })}
              />
            )}
          </div>
          <Textarea
            id={`${id}-prompt`}
            value={configuration.system_prompt}
            readOnly
            placeholder={empty}
            className="h-[min(42dvh,400px)] field-sizing-fixed resize-y overflow-y-auto bg-muted font-mono text-xs leading-relaxed"
          />
        </Field>
      </section>
    )
  }

  if (section === "summary") {
    const limits = [
      { label: "Summary threshold", value: `${configuration.summary_threshold} K tokens` },
      { label: "Recent messages retained", value: configuration.summary_keep_messages },
      { label: "Tool result token limit", value: `${configuration.summary_tool_result_token_limit} tokens` },
    ]
    return (
      <section className="space-y-4" aria-label={t("Context summarization")}>
        <dl className="grid gap-3 sm:grid-cols-3">
          {limits.map(({ label, value }) => (
            <div key={label} className="space-y-1 rounded-lg bg-muted px-3 py-2">
              <dt className="text-xs text-muted-foreground" title={t(label)}>{t(label)}</dt>
              <dd className="font-mono text-sm font-medium tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
        <Field>
          <div className="flex items-center justify-between gap-2">
            <FieldLabel htmlFor={`${id}-summary`}>{t("Summary prompt")}</FieldLabel>
            {user?.is_admin && (
              <AgentSummaryEditor
                agentId={agentId}
                value={configuration}
                onChange={(summary) => setConfiguration({ ...configuration, ...summary })}
              />
            )}
          </div>
          <Textarea
            id={`${id}-summary`}
            value={configuration.summary_prompt}
            readOnly
            placeholder={t("Default summary prompt")}
            className="h-[min(38dvh,340px)] field-sizing-fixed resize-y overflow-y-auto bg-muted font-mono text-xs leading-relaxed"
          />
        </Field>
      </section>
    )
  }

  if (section === "skills") {
    return (
      <div className="space-y-4">
        <ResourceList title={t("Assigned skills")} items={configuration.skills} empty={empty} />
        <Link
          to={`/agent?tab=skills&agent=${encodeURIComponent(agentId)}`}
          target="_blank"
          rel="noopener noreferrer"
          className={buttonVariants({ variant: "outline", size: "sm" })}
        >
          {t("Manage skills")}
          <ExternalLink aria-hidden />
        </Link>
      </div>
    )
  }

  return (
    <div className="space-y-5">
      {configuration.tools.every((tool): tool is string => typeof tool === "string") ? (
        <ResourceList title={t("Configured tools")} items={configuration.tools} empty={empty} />
      ) : (
        <section className="space-y-2">
          <h3 className="font-medium">{t("Configured tools")}</h3>
          <pre className="rounded-lg bg-muted p-3 font-mono text-xs break-all whitespace-pre-wrap">
            {JSON.stringify(configuration.tools, null, 2)}
          </pre>
        </section>
      )}
      {!user?.is_admin && (
        <ResourceList title={t("MCP servers")} items={configuration.mcps} empty={t("All configured servers")} />
      )}
    </div>
  )
}

function ResourceList({ title, items, empty }: { title: string; items: string[]; empty: string }) {
  return (
    <section className="space-y-2">
      <h3 className="font-medium">{title}</h3>
      {items.length ? (
        <ul className="flex flex-wrap gap-2">
          {items.map((item, index) => (
            <li key={`${item}-${index}`} className="min-w-0">
              <Badge variant="secondary" className="h-auto max-w-full rounded-md px-2 py-1 font-mono text-xs font-normal break-all whitespace-normal">
                {item}
              </Badge>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">{empty}</p>
      )}
    </section>
  )
}
