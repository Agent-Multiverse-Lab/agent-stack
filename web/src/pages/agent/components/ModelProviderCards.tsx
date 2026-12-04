import { useCallback, useEffect, useRef, useState } from "react"
import { Bot, ChevronRight, Eye, EyeOff, Plug, RefreshCw, Search, X } from "lucide-react"
import { toast } from "sonner"

import {
  createModelProvider,
  discoverProviderModels,
  getModelProvider,
  listModelProviders,
  saveModelProvider,
  testProviderConnection,
} from "@/api/model"
import type {
  CreateModelProviderRequest,
  ModelSettingsRequest,
} from "@/api/model"
import chatgptLogo from "@/assets/models/chatgpt-color.svg"
import deepseekLogo from "@/assets/models/deepseek-color.svg"
import geminiLogo from "@/assets/models/gemini-color.svg"
import minimaxLogo from "@/assets/models/minimax-color.svg"
import ollamaLogo from "@/assets/models/ollama-color.svg"
import openaiLogo from "@/assets/models/openai.svg"
import qwenLogo from "@/assets/models/qwen-color.svg"
import vllmLogo from "@/assets/models/vllm-color.svg"
import zhipuLogo from "@/assets/models/zhipu-color.svg"
import { Alert, AlertAction, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  Empty,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field"
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupInput,
} from "@/components/ui/input-group"
import { ItemGroup } from "@/components/ui/item"
import { Label } from "@/components/ui/label"
import { ScrollArea } from "@/components/ui/scroll-area"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { useAuth } from "@/context/AuthContext"
import { useTranslation } from "@/i18n"
import { SettingsModelOption } from "@/layouts/MainLayout/components/SettingsModelOption"
import { cn } from "@/lib/utils"
import type {
  ModelProtocol,
  ModelProvider,
  ModelProviderId,
  SettingsModel,
} from "@/types/model"

const providerLogos: Record<string, string> = {
  deepseek: deepseekLogo,
  dashscope: qwenLogo,
  qwen: qwenLogo,
  openai: openaiLogo,
  chatgpt: chatgptLogo,
  gemini: geminiLogo,
  zhipu: zhipuLogo,
  glm: zhipuLogo,
  minimax: minimaxLogo,
  ollama: ollamaLogo,
  vllm: vllmLogo,
}

function ProviderMark({
  providerId,
  className,
}: {
  providerId: string
  className?: string
}) {
  const logo = providerLogos[providerId.toLowerCase()]
  return (
    <span
      className={cn(
        "flex size-9 shrink-0 items-center justify-center rounded-lg border border-border/60 bg-muted/40 p-1.5",
        className
      )}
    >
      {logo ? (
        <img src={logo} alt="" className="size-full object-contain" />
      ) : (
        <Bot aria-hidden="true" className="size-4 text-muted-foreground" />
      )}
    </span>
  )
}

interface Draft extends ModelSettingsRequest {
  key: string
  keyEdited: boolean
  hasKey: boolean
  initialized: boolean
}

const emptyDraft = (): Draft => ({
  base_url: "",
  embedding_base_url: "",
  rerank_base_url: "",
  api_key_env: "",
  is_enabled: false,
  models: [],
  key: "",
  keyEdited: false,
  hasKey: false,
  initialized: false,
})

const providerDraft = (value: ModelProvider): Draft => ({
  base_url: value.base_url,
  embedding_base_url: value.embedding_base_url,
  rerank_base_url: value.rerank_base_url,
  api_key_env: value.api_key_env,
  is_enabled: value.is_enabled,
  models: value.models.map((model) => ({
    model_id: model.model_id,
    category: model.category ?? "chat",
    capabilities: model.capabilities ?? [],
  })),
  key: "",
  keyEdited: false,
  hasKey: value.has_api_key,
  initialized: true,
})

const emptyCreateForm = (): CreateModelProviderRequest => ({
  provider_id: "",
  name: "",
  protocol: "openai_compatible",
  base_url: "",
  embedding_base_url: "",
  rerank_base_url: "",
  api_key: "",
  is_enabled: false,
  models: [],
})

export function ModelProviderCards({
  createOpen,
  onCreateOpenChange,
}: {
  createOpen: boolean
  onCreateOpenChange: (open: boolean) => void
}) {
  const { t, i18n } = useTranslation()
  const { accessToken } = useAuth()
  const [providers, setProviders] = useState<ModelProvider[]>([])
  const [selected, setSelected] = useState<ModelProviderId>("")
  const [dialogOpen, setDialogOpen] = useState(false)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [createForm, setCreateForm] = useState<CreateModelProviderRequest>(emptyCreateForm)
  const [creating, setCreating] = useState(false)
  const [drafts, setDrafts] = useState<Partial<Record<string, Draft>>>({})
  const draft = drafts[selected] ?? emptyDraft()
  const [listLoading, setListLoading] = useState(true)
  const [listError, setListError] = useState("")
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState(false)
  const [busy, setBusy] = useState<"save" | "discover" | "test" | null>(null)
  const [candidates, setCandidates] = useState<SettingsModel[] | null>(null)
  const [chosen, setChosen] = useState<string[]>([])
  const [search, setSearch] = useState("")
  const [revealKey, setRevealKey] = useState(false)
  const [reloadKey, setReloadKey] = useState(0)
  const version = useRef(0)

  const provider = providers.find((item) => item.provider_id === selected)
  const blocked = detailLoading || detailError || busy !== null || !provider
  const filteredCandidates =
    candidates?.filter((model) =>
      model.model_id.toLowerCase().includes(search.toLowerCase())
    ) ?? []

  function edit(patch: Partial<Draft>) {
    if (!selected) return
    setDrafts((previous) => ({
      ...previous,
      [selected]: { ...(previous[selected] ?? emptyDraft()), ...patch },
    }))
  }

  const loadDetail = useCallback(
    async (providerId: ModelProviderId, force = false) => {
      if (!providerId) return
      const current = ++version.current
      setDetailLoading(true)
      setDetailError(false)
      try {
        const value = await getModelProvider(providerId)
        if (current !== version.current) return
        if (value.embedding_base_url || value.rerank_base_url) {
          setAdvancedOpen(true)
        }
        setDrafts((previous) =>
          !force && previous[providerId]?.initialized
            ? previous
            : {
                ...previous,
                [providerId]: providerDraft(value),
              }
        )
      } catch (error) {
        if (current === version.current) {
          setDetailError(true)
          toast.error(error instanceof Error ? error.message : i18n.t("Load failed"))
        }
      } finally {
        if (current === version.current) setDetailLoading(false)
      }
    },
    [i18n]
  )

  useEffect(() => {
    let cancelled = false
    const current = ++version.current
    setProviders([])
    setSelected("")
    setDialogOpen(false)
    setAdvancedOpen(false)
    setDrafts({})
    setCandidates(null)
    setChosen([])
    setSearch("")
    setRevealKey(false)
    setListError("")
    setDetailError(false)
    if (!accessToken) {
      setListLoading(false)
      return
    }
    setListLoading(true)
    void listModelProviders()
      .then((items) => {
        if (cancelled || current !== version.current) return
        setProviders(items)
        setDrafts(
          Object.fromEntries(
            items.map((item) => [item.provider_id, providerDraft(item)])
          )
        )
        setListLoading(false)
      })
      .catch((error: unknown) => {
        if (cancelled || current !== version.current) return
        const message = error instanceof Error ? error.message : i18n.t("Load failed")
        setListError(message)
        setListLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [accessToken, i18n, reloadKey])

  function handleOpenProvider(providerId: ModelProviderId) {
    setSelected(providerId)
    setRevealKey(false)
    setDetailError(false)
    const currentDraft = drafts[providerId]
    setAdvancedOpen(Boolean(currentDraft?.embedding_base_url || currentDraft?.rerank_base_url))
    setDialogOpen(true)
    if (!currentDraft?.initialized) {
      void loadDetail(providerId)
    }
  }

  function request(): ModelSettingsRequest {
    return {
      base_url: draft.base_url,
      embedding_base_url: draft.embedding_base_url,
      rerank_base_url: draft.rerank_base_url,
      api_key_env: draft.api_key_env,
      is_enabled: draft.is_enabled,
      models: draft.models.map((model) => ({
        ...model,
        capabilities: [...model.capabilities],
      })),
      ...(draft.keyEdited ? { api_key: draft.key } : {}),
    }
  }

  async function act(action: "save" | "discover" | "test") {
    if (blocked || !selected) return
    const current = version.current
    const body = request()
    setBusy(action)
    try {
      if (action === "save") {
        const result = await saveModelProvider(selected, body)
        if (current !== version.current) return
        let saved: ModelProvider
        try {
          saved = await getModelProvider(selected)
        } catch {
          if (current !== version.current) return
          edit({ key: "", keyEdited: false })
          toast.warning(t("Saved, but reloading the provider failed"))
          return
        }
        if (current !== version.current) return
        setDrafts((previous) => ({
          ...previous,
          [selected]: providerDraft(saved),
        }))
        setProviders((previous) =>
          previous.map((item) =>
            item.provider_id === selected ? saved : item
          )
        )
        if (result.cache_refreshed) toast.success(t("Saved"))
        else toast.warning(t("Saved, but refreshing the model cache failed"))
        setDialogOpen(false)
      } else if (action === "discover") {
        const result = await discoverProviderModels(selected, body)
        if (current !== version.current) return
        setCandidates([
          ...new Map(
            [...body.models, ...result].map((model) => [model.model_id, model])
          ).values(),
        ])
        setChosen(body.models.map((model) => model.model_id))
        setSearch("")
      } else {
        const result = await testProviderConnection(selected, body)
        if (current !== version.current) return
        if (result.success) {
          toast.success(
            t("Connection succeeded · {{ms}} ms", {
              ms: Math.round(result.elapsed_ms),
            })
          )
        } else {
          toast.error(
            `${t("Connection failed: {{error}}", {
              error: result.error ?? "unknown",
            })}${result.status_code ? ` (${result.status_code})` : ""}`
          )
        }
      }
    } catch (error) {
      if (current === version.current) {
        toast.error(error instanceof Error ? error.message : t("Operation failed"))
      }
    } finally {
      if (current === version.current) setBusy(null)
    }
  }

  async function handleCreateProvider() {
    if (
      creating ||
      !createForm.provider_id.trim() ||
      !createForm.name.trim() ||
      !createForm.base_url.trim()
    ) {
      toast.error(t("Provider ID, display name, and base URL are required"))
      return
    }
    setCreating(true)
    try {
      const result = await createModelProvider({
        ...createForm,
        provider_id: createForm.provider_id.trim(),
        name: createForm.name.trim(),
        base_url: createForm.base_url.trim(),
        embedding_base_url: createForm.embedding_base_url.trim(),
        rerank_base_url: createForm.rerank_base_url.trim(),
      })
      if (result.cache_refreshed) toast.success(t("Saved"))
      else toast.warning(t("Saved, but refreshing the model cache failed"))
      onCreateOpenChange(false)
      setCreateForm(emptyCreateForm())
      setReloadKey((value) => value + 1)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t("Operation failed"))
    } finally {
      setCreating(false)
    }
  }

  const createProviderDialog = (
    <Dialog
      open={createOpen}
      onOpenChange={(open) => {
        if (creating) return
        onCreateOpenChange(open)
        if (!open) setCreateForm(emptyCreateForm())
      }}
    >
      <DialogContent
        className="z-[100] flex max-h-[min(680px,calc(100dvh-48px))] w-[calc(100vw-32px)] max-w-md flex-col gap-0 overflow-hidden p-0"
        overlayClassName="z-[90]"
      >
        <DialogHeader className="shrink-0 border-b border-border px-6 py-4 pr-12">
          <DialogTitle className="text-base font-semibold">{t("Add provider")}</DialogTitle>
          <DialogDescription className="sr-only">{t("Add provider")}</DialogDescription>
        </DialogHeader>
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-5">
          <FieldGroup className="gap-3.5">
            <div className="grid grid-cols-2 gap-3">
              <Field>
                <FieldLabel htmlFor="create-provider-id">{t("Provider ID")}</FieldLabel>
                <InputGroup>
                  <InputGroupInput
                    id="create-provider-id"
                    value={createForm.provider_id}
                    onChange={(event) =>
                      setCreateForm((prev) => ({ ...prev, provider_id: event.target.value }))
                    }
                    disabled={creating}
                    placeholder="openai"
                    autoComplete="off"
                    spellCheck={false}
                  />
                </InputGroup>
              </Field>
              <Field>
                <FieldLabel htmlFor="create-provider-name">{t("Display name")}</FieldLabel>
                <InputGroup>
                  <InputGroupInput
                    id="create-provider-name"
                    value={createForm.name}
                    onChange={(event) =>
                      setCreateForm((prev) => ({ ...prev, name: event.target.value }))
                    }
                    disabled={creating}
                    placeholder="OpenAI"
                    autoComplete="off"
                  />
                </InputGroup>
              </Field>
            </div>
            <Field>
              <FieldLabel htmlFor="create-provider-protocol">{t("Protocol")}</FieldLabel>
              <Select
                value={createForm.protocol}
                onValueChange={(value) =>
                  setCreateForm((prev) => ({ ...prev, protocol: value as ModelProtocol }))
                }
                disabled={creating}
              >
                <SelectTrigger id="create-provider-protocol">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent className="z-[1100]">
                  <SelectItem value="openai_compatible">openai_compatible</SelectItem>
                  <SelectItem value="anthropic">anthropic</SelectItem>
                  <SelectItem value="gemini">gemini</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field>
              <FieldLabel htmlFor="create-provider-base-url">{t("Base URL")}</FieldLabel>
              <InputGroup>
                <InputGroupInput
                  id="create-provider-base-url"
                  value={createForm.base_url}
                  onChange={(event) =>
                    setCreateForm((prev) => ({ ...prev, base_url: event.target.value }))
                  }
                  type="url"
                  disabled={creating}
                  placeholder="https://api.example.com/v1"
                  autoComplete="off"
                  spellCheck={false}
                />
              </InputGroup>
            </Field>
            <Field>
              <FieldLabel htmlFor="create-provider-api-key">API Key</FieldLabel>
              <InputGroup>
                <InputGroupInput
                  id="create-provider-api-key"
                  value={createForm.api_key ?? ""}
                  onChange={(event) =>
                    setCreateForm((prev) => ({ ...prev, api_key: event.target.value }))
                  }
                  type="password"
                  disabled={creating}
                  placeholder="sk-..."
                  autoComplete="off"
                  spellCheck={false}
                />
              </InputGroup>
            </Field>
          </FieldGroup>
        </div>
        <DialogFooter className="shrink-0 flex-row justify-end gap-2 border-t border-border px-6 py-3.5">
          <Button
            type="button"
            variant="ghost"
            disabled={creating}
            onClick={() => onCreateOpenChange(false)}
          >
            {t("Cancel")}
          </Button>
          <Button type="button" disabled={creating} onClick={() => void handleCreateProvider()}>
            {creating ? (
              <>
                <Spinner />
                {t("Creating...")}
              </>
            ) : (
              t("Create")
            )}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )

  if (listLoading) {
    return (
      <div
        className="flex min-h-60 items-center justify-center gap-2 text-sm text-muted-foreground"
        role="status"
      >
        <Spinner className="size-5" />
        {t("Loading...")}
      </div>
    )
  }

  if (listError) {
    return (
      <div
        className="flex min-h-60 flex-col items-center justify-center gap-3 text-center"
        role="alert"
      >
        <p className="text-sm font-medium">{t("Load failed")}</p>
        <p className="max-w-lg text-sm text-muted-foreground">{listError}</p>
        <Button variant="outline" onClick={() => setReloadKey((value) => value + 1)}>
          {t("Retry")}
        </Button>
      </div>
    )
  }

  if (!providers.length) {
    return (
      <>
        <Empty className="min-h-60">
          <EmptyMedia>
            <Bot aria-hidden="true" />
          </EmptyMedia>
          <EmptyTitle>{t("No models available")}</EmptyTitle>
        </Empty>
        {createProviderDialog}
      </>
    )
  }

  return (
    <>
      <section className="space-y-3" aria-labelledby="model-providers-heading">
        <h2
          id="model-providers-heading"
          className="flex items-center gap-2 text-xs font-medium tracking-wide text-muted-foreground"
        >
          <span>{t("Model providers")}</span>
          <Badge variant="secondary" className="rounded-md px-1.5 font-normal tabular-nums">
            {providers.length}
          </Badge>
        </h2>
        <ul
          aria-label={t("Model providers")}
          className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3"
        >
          {providers.map((item) => {
            const itemDraft = drafts[item.provider_id]
            const isEnabled = itemDraft?.initialized ? itemDraft.is_enabled : item.is_enabled
            const hasKey = itemDraft?.initialized ? itemDraft.hasKey : item.has_api_key
            const models = itemDraft?.models ?? []
            const previewModels = models.slice(0, 2)
            const remainingCount = models.length - previewModels.length

            return (
              <li key={item.provider_id} className="h-full">
                <article aria-label={item.name} className="h-full">
                  <Card className="relative h-full cursor-pointer gap-3 rounded-xl border border-border bg-card p-4 transition-colors hover:border-input hover:bg-muted/35">
                    <div className={cn("flex flex-1 flex-col gap-3", !isEnabled && "opacity-75")}>
                      <div className="flex min-w-0 items-center justify-between gap-3">
                        <div className="flex min-w-0 items-center gap-3">
                          <ProviderMark providerId={item.provider_id} />
                          <div className="min-w-0 space-y-0.5">
                            <h3 className="truncate text-sm font-semibold tracking-tight">{item.name}</h3>
                            <p className="truncate font-mono text-xs text-muted-foreground">{item.provider_id}</p>
                          </div>
                        </div>
                        <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
                          <span
                            aria-hidden
                            className={cn(
                              "size-1.5 rounded-full",
                              isEnabled ? "bg-success" : "bg-muted-foreground/35"
                            )}
                          />
                          <span>{t(isEnabled ? "Enabled" : "Disabled")}</span>
                        </span>
                      </div>

                      <div className="flex min-h-[2.6rem] items-center">
                        {models.length > 0 ? (
                          <div className="flex min-w-0 items-center gap-1.5">
                            <p className="truncate font-mono text-xs text-muted-foreground">
                              {previewModels.map((model) => model.model_id).join(" · ")}
                            </p>
                            {remainingCount > 0 && (
                              <span className="shrink-0 font-mono text-xs text-muted-foreground/80 tabular-nums">
                                +{remainingCount}
                              </span>
                            )}
                          </div>
                        ) : (
                          <p className="truncate text-[13px] text-muted-foreground">
                            {hasKey ? t("No models available") : t("Not configured")}
                          </p>
                        )}
                      </div>
                    </div>
                    <Button
                      type="button"
                      variant="ghost"
                      aria-label={item.name}
                      onClick={() => handleOpenProvider(item.provider_id)}
                      className="absolute inset-0 z-10 h-full w-full rounded-xl border-0 p-0 hover:bg-transparent focus-visible:ring-inset"
                    />
                  </Card>
                </article>
              </li>
            )
          })}
        </ul>
      </section>

      <Sheet
        open={dialogOpen}
        onOpenChange={(open) => {
          if (busy !== null) return
          if (!open) {
            setCandidates(null)
            setDialogOpen(false)
          }
        }}
      >
        <SheetContent
          side="right"
          showCloseButton={false}
          className="gap-0 rounded-none data-[side=right]:w-[30rem] data-[side=right]:max-w-[30rem]"
        >
          <SheetHeader className="shrink-0 flex-row items-center justify-between gap-3 border-b border-border px-6 py-4">
            <div className="flex min-w-0 items-center gap-3">
              {provider && <ProviderMark providerId={provider.provider_id} />}
              <SheetTitle className="min-w-0 truncate text-base font-semibold tracking-tight">
                {provider?.name ?? t("Models")}
              </SheetTitle>
            </div>
            <SheetDescription className="sr-only">
              {provider?.name ?? t("Model providers")}
            </SheetDescription>
            <SheetClose
              render={
                <Button
                  variant="ghost"
                  size="icon-sm"
                  disabled={busy !== null}
                  aria-label={t("Close")}
                />
              }
            >
              <X aria-hidden />
            </SheetClose>
          </SheetHeader>

          <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-6 py-5" aria-busy={detailLoading}>
            {detailLoading ? (
              <Alert>
                <Spinner className="text-muted-foreground" />
                <AlertTitle>{t("Loading")}</AlertTitle>
              </Alert>
            ) : detailError ? (
              <Alert variant="destructive">
                <AlertTitle>{t("Load failed")}</AlertTitle>
                <AlertAction>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => void loadDetail(selected, true)}
                  >
                    <RefreshCw />
                    {t("Retry")}
                  </Button>
                </AlertAction>
              </Alert>
            ) : null}

            <div className="flex items-center justify-between gap-3 rounded-lg bg-muted/40 px-3.5 py-2.5">
              <Label htmlFor="provider-enabled" className="text-sm font-medium">
                {t("Enable provider")}
              </Label>
              <Switch
                id="provider-enabled"
                aria-label={t("Enable provider")}
                checked={draft.is_enabled}
                disabled={blocked}
                onCheckedChange={(checked) => edit({ is_enabled: checked })}
              />
            </div>

            <FieldGroup className="gap-3.5">
              <Field>
                <FieldLabel htmlFor="provider-base-url">{t("Base URL")}</FieldLabel>
                <InputGroup>
                  <InputGroupInput
                    id="provider-base-url"
                    value={draft.base_url}
                    onChange={(event) => edit({ base_url: event.target.value })}
                    type="url"
                    disabled={blocked}
                    placeholder="https://api.example.com/v1"
                    autoComplete="off"
                    spellCheck={false}
                  />
                </InputGroup>
              </Field>
              <Field>
                <FieldLabel htmlFor="provider-api-key">API Key</FieldLabel>
                <InputGroup>
                  <InputGroupInput
                    id="provider-api-key"
                    value={draft.key}
                    onChange={(event) =>
                      edit({ key: event.target.value, keyEdited: true })
                    }
                    type={revealKey ? "text" : "password"}
                    disabled={blocked}
                    placeholder={draft.hasKey ? "••••••••••••••••" : "sk-..."}
                    autoComplete="off"
                    spellCheck={false}
                  />
                  <InputGroupAddon align="inline-end">
                    <InputGroupButton
                      size="icon-xs"
                      aria-label={revealKey ? t("Hide API Key") : t("Show API Key")}
                      disabled={blocked}
                      onClick={() => setRevealKey(!revealKey)}
                    >
                      {revealKey ? <EyeOff /> : <Eye />}
                    </InputGroupButton>
                  </InputGroupAddon>
                </InputGroup>
              </Field>
              <Field>
                <FieldLabel htmlFor="provider-api-key-env">{t("API Key Env")}</FieldLabel>
                <InputGroup>
                  <InputGroupInput
                    id="provider-api-key-env"
                    value={draft.api_key_env ?? ""}
                    onChange={(event) => edit({ api_key_env: event.target.value })}
                    disabled={blocked}
                    placeholder="OPENAI_API_KEY"
                    autoComplete="off"
                    spellCheck={false}
                  />
                </InputGroup>
              </Field>
            </FieldGroup>

            <Collapsible open={advancedOpen} onOpenChange={setAdvancedOpen}>
              <CollapsibleTrigger
                render={
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="-ml-2 h-7 gap-1.5 px-2 text-xs font-normal text-muted-foreground hover:text-foreground"
                  />
                }
              >
                <ChevronRight
                  className={cn("size-3.5 transition-transform", advancedOpen && "rotate-90")}
                  aria-hidden
                />
                {t("Advanced endpoints")}
              </CollapsibleTrigger>
              <CollapsibleContent className="pt-3">
                <FieldGroup className="gap-3.5">
                  <Field>
                    <FieldLabel htmlFor="provider-embedding-base-url">
                      {t("Embedding Base URL")}
                    </FieldLabel>
                    <InputGroup>
                      <InputGroupInput
                        id="provider-embedding-base-url"
                        value={draft.embedding_base_url}
                        onChange={(event) =>
                          edit({ embedding_base_url: event.target.value })
                        }
                        type="url"
                        disabled={blocked}
                        placeholder="https://api.example.com/v1/embeddings"
                        autoComplete="off"
                        spellCheck={false}
                      />
                    </InputGroup>
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="provider-rerank-base-url">
                      {t("Rerank Base URL")}
                    </FieldLabel>
                    <InputGroup>
                      <InputGroupInput
                        id="provider-rerank-base-url"
                        value={draft.rerank_base_url}
                        onChange={(event) =>
                          edit({ rerank_base_url: event.target.value })
                        }
                        type="url"
                        disabled={blocked}
                        placeholder="https://api.example.com/v1/reranks"
                        autoComplete="off"
                        spellCheck={false}
                      />
                    </InputGroup>
                  </Field>
                </FieldGroup>
              </CollapsibleContent>
            </Collapsible>

            <div className="space-y-3 border-t border-border pt-5">
              <div className="flex items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                  <h3 className="text-sm font-medium">{t("Models")}</h3>
                  {draft.models.length > 0 && (
                    <Badge variant="secondary" className="rounded-md px-1.5 font-normal tabular-nums">
                      {draft.models.length}
                    </Badge>
                  )}
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={blocked}
                  onClick={() => void act("discover")}
                >
                  {busy === "discover" ? (
                    <>
                      <Spinner aria-hidden />
                      {t("Discovering...")}
                    </>
                  ) : (
                    <>
                      <RefreshCw className="size-3.5" aria-hidden />
                      {t("Discover models")}
                    </>
                  )}
                </Button>
              </div>

              {draft.models.length ? (
                <ScrollArea className="max-h-60">
                  <ItemGroup aria-label={t("Configured models")} className="gap-2 pr-2">
                    {draft.models.map((model) => (
                      <SettingsModelOption
                        key={model.model_id}
                        model={model}
                        isDisabled={blocked}
                      />
                    ))}
                  </ItemGroup>
                </ScrollArea>
              ) : (
                <p className="rounded-lg border border-dashed border-border px-4 py-6 text-center text-xs text-muted-foreground">
                  {t("No models available")}
                </p>
              )}
            </div>
          </div>

          <SheetFooter className="shrink-0 flex-row items-center justify-between gap-3 border-t border-border px-6 py-3.5">
            <Button
              type="button"
              variant="outline"
              size="sm"
              aria-label={t("Test model connection")}
              disabled={blocked}
              onClick={() => void act("test")}
            >
              {busy === "test" ? (
                <Spinner aria-hidden />
              ) : (
                <Plug className="size-3.5" aria-hidden />
              )}
              {t("Test connection")}
            </Button>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="ghost"
                disabled={busy !== null}
                onClick={() => setDialogOpen(false)}
              >
                {t("Cancel")}
              </Button>
              <Button
                type="button"
                disabled={blocked}
                onClick={() => void act("save")}
              >
                {busy === "save" ? (
                  <>
                    <Spinner aria-hidden />
                    {t("Saving...")}
                  </>
                ) : (
                  t("Save")
                )}
              </Button>
            </div>
          </SheetFooter>
        </SheetContent>
      </Sheet>

      <Dialog
        open={candidates !== null}
        onOpenChange={(open) => {
          if (!open) setCandidates(null)
        }}
      >
        <DialogContent
          className="z-[1100] max-w-md p-5"
          overlayClassName="z-[1090]"
        >
          <DialogHeader>
            <DialogTitle className="text-sm font-semibold">
              {t("Select chat models")}
            </DialogTitle>
            <DialogDescription className="sr-only">
              {t("Select chat models to enable")}
            </DialogDescription>
          </DialogHeader>
          <InputGroup className="my-3 h-8 text-xs">
            <InputGroupAddon>
              <Search className="size-3.5" />
            </InputGroupAddon>
            <InputGroupInput
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              aria-label={t("Search models")}
              placeholder={t("Search models")}
              className="h-8 text-xs"
            />
          </InputGroup>
          <ScrollArea className="h-72">
            {filteredCandidates.length ? (
              <ItemGroup aria-label={t("Available models")} className="gap-1.5 pr-2">
                {filteredCandidates.map((model) => (
                  <SettingsModelOption
                    key={model.model_id}
                    model={model}
                    isSelected={chosen.includes(model.model_id)}
                    isDisabled={busy !== null}
                    onSelectedChange={(isSelected) =>
                      setChosen((previous) =>
                        isSelected
                          ? [...previous, model.model_id]
                          : previous.filter((id) => id !== model.model_id)
                      )
                    }
                  />
                ))}
              </ItemGroup>
            ) : (
              <Empty className="h-full border-0">
                <EmptyHeader>
                  <EmptyMedia variant="icon">
                    <Search />
                  </EmptyMedia>
                  <EmptyTitle>{t("No models available")}</EmptyTitle>
                </EmptyHeader>
              </Empty>
            )}
          </ScrollArea>
          <DialogFooter className="border-0 bg-transparent p-0">
            <Button
              type="button"
              variant="ghost"
              onClick={() => setCandidates(null)}
              className="rounded-md px-3 py-2 text-sm hover:bg-accent"
            >
              {t("Cancel")}
            </Button>
            <Button
              type="button"
              className="rounded-md px-4 py-2 text-sm"
              onClick={() => {
                edit({
                  models: (candidates ?? []).filter((model) =>
                    chosen.includes(model.model_id)
                  ),
                })
                setCandidates(null)
              }}
            >
              {t("Confirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      {createProviderDialog}
    </>
  )
}
