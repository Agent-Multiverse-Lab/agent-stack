import { useEffect, useId, useRef, useState } from "react"

import { createSchedule, updateSchedule, type Schedule, type ScheduleCreate, type ScheduleUpdate } from "@/api/schedule"
import { createThread, listChatAgents, type ThreadMetadataResponse } from "@/api/thread"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Textarea } from "@/components/ui/textarea"
import { useModel } from "@/context/ModelContext"
import { useProjects } from "@/context/projects"
import { useTranslation } from "@/i18n"
import { ScheduleSessionPicker } from "@/pages/schedules/ScheduleSessionPicker"
import { stateOf } from "@/pages/schedules/schedule-state"

type Option = { value: string; label: string }

function Choice({ label, value, options, onChange }: {
  label: string
  value: string
  options: Option[]
  onChange: (value: string) => void
}) {
  const id = useId()
  return (
    <div className="grid min-w-0 gap-2">
      <Label htmlFor={id}>{label}</Label>
      <Select items={options} value={value} onValueChange={(next) => { if (next !== null) onChange(next) }}>
        <SelectTrigger id={id} aria-label={label} className="w-full min-w-0">
          <SelectValue className="block truncate" />
        </SelectTrigger>
        <SelectContent alignItemWithTrigger={false} className="max-h-64 max-w-[90vw]">
          {options.map((option) => (
            <SelectItem key={option.value} value={option.value}>
              <span className="block max-w-[min(30rem,75vw)] truncate">{option.label}</span>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  )
}

// datetime-local 使用浏览器本地时间，提交时再转换到 UTC。
function localTime(date: Date) {
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16)
}

const frequencies = [
  ["", "Once"], ["60", "Every hour"], ["1440", "Every 24 hours"],
  ["10080", "Every 7 days"], ["custom", "Custom interval"],
] as const

interface EditorProps {
  schedule: Schedule | null
  onClose: () => void
  onSaved: (schedule: Schedule) => void
}

export function ScheduledAgentEditor({ schedule, onClose, onSaved }: EditorProps) {
  const { t } = useTranslation()
  const { models, selectedModelId, loading: modelsLoading, refreshModels } = useModel()
  const { projects, refresh, error: projectError, loading: projectsLoading } = useProjects()
  const [name, setName] = useState(schedule?.name ?? "")
  const [query, setQuery] = useState(schedule?.query ?? "")
  const [model, setModel] = useState(schedule?.model_spec ?? "")
  const [session, setSession] = useState<ThreadMetadataResponse | null>(null)
  const [newChat, setNewChat] = useState(false)
  const [agent, setAgent] = useState("")
  const [agents, setAgents] = useState<Option[]>([])
  const [agentError, setAgentError] = useState("")
  const [retry, setRetry] = useState(0)
  const [project, setProject] = useState("")
  const [restart] = useState(() => schedule && stateOf(schedule) === "Ended")
  const [originalTime] = useState(() => schedule?.next_fire_at && !restart ? localTime(new Date(schedule.next_fire_at)) : "")
  const [time, setTime] = useState(() => originalTime || localTime(new Date(Date.now() + 3_600_000)))
  const [interval, setInterval] = useState(String(schedule?.interval_minutes ?? ""))
  const [custom, setCustom] = useState(!frequencies.some(([value]) => value === interval))
  const [error, setError] = useState("")
  const [saving, setSaving] = useState(false)
  const keys = useRef(new Map<string, string>())
  const creatingChat = newChat && !session
  const agentId = agent || agents[0]?.value || ""
  const chatModel = creatingChat ? selectedModelId : session?.config_snapshot?.model_spec
  const modelOptions = models.filter((item) => item.is_available).map((item) => ({
    value: item.id, label: `${item.provider_name} · ${item.name}`,
  }))
  if (model && !modelOptions.some((option) => option.value === model)) {
    modelOptions.push({ value: model, label: model })
  }

  useEffect(() => {
    if (!creatingChat) return
    let active = true
    setAgentError("")
    listChatAgents().then((items) => {
      if (!active) return
      const choices = items.filter((item) => item.enabled && !item.internal_only)
        .map((item) => ({ value: item.id, label: item.name || item.id }))
      setAgents(choices)
      if (!choices.length) setAgentError(t("No agent is available for chat"))
    }).catch((cause: unknown) => {
      if (active) setAgentError(cause instanceof Error ? cause.message : t("Request failed"))
    })
    return () => { active = false }
  }, [creatingChat, retry, t])

  // 会话与定时任务分别创建。重试相同请求时，复用各自的请求标识。
  function requestId(data: unknown) {
    const key = JSON.stringify(data)
    const id = keys.current.get(key) ?? crypto.randomUUID()
    keys.current.set(key, id)
    return id
  }

  async function handleSave(event: React.FormEvent) {
    event.preventDefault()
    if (saving) return
    const start = new Date(time)
    const minutes = custom || interval ? Number(interval) : null
    if (!query.trim()) return setError(t("Enter task instructions."))
    if (time !== originalTime && (!(start.getTime() > Date.now()) || localTime(start) !== time)) {
      return setError(t("Choose a valid future time."))
    }
    if (minutes !== null && (!Number.isInteger(minutes) || minutes < 1 || minutes > 525600)) {
      return setError(t("Enter a whole number from 1 to 525600."))
    }
    if (!schedule && !session && !creatingChat) return setError(t("Choose an existing chat or create one."))
    if (!schedule && !model && !chatModel) return setError(t("Select an enabled model"))
    const fields = {
      name: name.trim() || null,
      query: query.trim(),
      model_spec: model || null,
      interval_minutes: minutes,
    }
    setSaving(true)
    setError("")
    try {
      if (schedule) {
        // 不回写未修改的时间，避免覆盖调度器推进的时刻与秒精度。
        const changes: ScheduleUpdate = {}
        if (fields.name !== schedule.name) changes.name = fields.name
        if (fields.query !== schedule.query) changes.query = fields.query
        if (fields.model_spec !== schedule.model_spec) changes.model_spec = fields.model_spec
        if (minutes !== schedule.interval_minutes) changes.interval_minutes = minutes
        if (time !== originalTime) changes.start_at = start.toISOString()
        if (restart) changes.enabled = true
        if (!Object.keys(changes).length) return onClose()
        onSaved(await updateSchedule(schedule.schedule_id, changes))
      } else {
        let target = session
        if (!target) {
          const spec = model || selectedModelId
          target = await createThread(agentId, spec, project || undefined, requestId([agentId, spec, project]))
          setSession(target)
          refresh()
        }
        const payload: ScheduleCreate = { ...fields, start_at: start.toISOString(), thread_id: target.thread_id }
        onSaved(await createSchedule(payload, requestId(payload)))
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Request failed"))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !saving) onClose() }}>
      <DialogContent showCloseButton={!saving} className="flex max-h-[94dvh] w-[calc(100%-2rem)] max-w-xl flex-col gap-0 overflow-hidden p-0">
        <DialogHeader className="px-5 pt-5 pb-3">
          <DialogTitle className="text-base">{t(schedule ? "Edit schedule" : "New schedule")}</DialogTitle>
          <DialogDescription>{t("Each run sends the instructions to the same chat.")}</DialogDescription>
        </DialogHeader>
        <form className="flex min-h-0 flex-col" onSubmit={handleSave}>
          <fieldset disabled={saving} className="grid min-h-0 min-w-0 gap-4 overflow-y-auto px-5 py-2">
            <Label className="grid gap-2">{t("Task name")}
              <Input placeholder={t("Optional")} maxLength={255} value={name} onChange={(event) => setName(event.target.value)} />
            </Label>
            <Label className="grid gap-2">{t("Task instructions")}
              <Textarea className="min-h-20 max-h-48 font-normal" required maxLength={32000}
                placeholder={t("What should the agent do each time?")} value={query} onChange={(event) => setQuery(event.target.value)} />
            </Label>
            <div className="grid min-w-0 gap-2">
              <div className="flex items-center justify-between">
                <span className="font-medium">{t("Chat")}</span>
                {!schedule && <Button type="button" variant="link" size="sm" onClick={() => {
                  setSession(null)
                  setNewChat(!session && !newChat)
                  setError("")
                }}>{t(session ? "Change chat" : newChat ? "Use existing chat" : "New chat")}</Button>}
              </div>
              {schedule || session ? (
                <div className="min-w-0 text-muted-foreground">
                  <p className="truncate">{schedule?.thread_title || session?.title || t("Untitled Session")} · {schedule?.agent_id || session?.agent_id}</p>
                  {newChat && !saving && <p role="status" className="text-xs">{t("Chat created. Retrying uses this chat.")}</p>}
                </div>
              ) : newChat ? (
                <div className="grid min-w-0 gap-3 sm:grid-cols-2">
                  {agentError ? <p role="alert" className="text-destructive">{agentError}
                    <Button type="button" variant="ghost" onClick={() => setRetry((value) => value + 1)}>{t("Retry")}</Button>
                  </p> : !agents.length ? <p role="status">{t("Loading…")}</p>
                    : <Choice label={t("Agent")} options={agents} value={agentId} onChange={setAgent} />}
                  <Choice label={t("Project")} value={project} onChange={setProject}
                    options={[{ value: "", label: t("No project") }, ...projects.map((item) => ({ value: item.project_id, label: item.name }))]} />
                  {projectError && <p role="alert" className="text-destructive">{projectError}
                    <Button type="button" variant="ghost" onClick={refresh} disabled={projectsLoading}>{t("Retry")}</Button>
                  </p>}
                </div>
              ) : <ScheduleSessionPicker onSelect={setSession} />}
            </div>
            <Choice label={t("Model")} value={model} onChange={setModel} options={[{
              value: "", label: typeof chatModel === "string" && chatModel
                ? t("Use chat model ({{model}})", { model: chatModel }) : t("Use chat model"),
            }, ...modelOptions]} />
            {!models.length && !modelsLoading && <p role="status" className="text-xs text-muted-foreground">{t("No models available")}
              <Button type="button" size="sm" variant="link" onClick={() => void refreshModels()}>{t("Retry")}</Button>
            </p>}
            <div className="grid min-w-0 items-start gap-3 sm:grid-cols-2">
              <div className="grid min-w-0 gap-1">
                <Label className="grid min-w-0 gap-2">{t("Next run")}
                  <Input type="datetime-local" required value={time} onChange={(event) => setTime(event.target.value)} />
                </Label>
                <span className="text-xs text-muted-foreground">{Intl.DateTimeFormat().resolvedOptions().timeZone}</span>
              </div>
              <Choice label={t("Repeat")} value={custom ? "custom" : interval}
                options={frequencies.map(([value, label]) => ({ value, label: t(label) }))}
                onChange={(value) => {
                  setCustom(value === "custom")
                  setInterval(value === "custom" ? interval || "30" : value)
                }} />
              {custom && <Label className="grid gap-2">{t("Interval in minutes")}
                <Input type="number" min={1} max={525600} step={1} required value={interval} onChange={(event) => setInterval(event.target.value)} />
              </Label>}
            </div>
          </fieldset>
          {error && <p role="alert" className="px-5 pt-2 text-sm wrap-anywhere text-destructive">{error}</p>}
          <DialogFooter className="px-5 pt-3 pb-5">
            <Button type="button" variant="outline" disabled={saving} onClick={onClose}>{t("Cancel")}</Button>
            <Button type="submit" disabled={saving || (creatingChat && (!agentId || !!agentError))}>
              {t(saving ? "Saving…" : restart ? "Save and enable" : schedule ? "Save changes" : "Create schedule")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
