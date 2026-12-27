import { useCallback, useEffect, useRef, useState } from "react"
import { Bot, ChevronRight, Eye, EyeOff, Plug, RefreshCw, Search, Trash2, X } from "lucide-react"
import { toast } from "sonner"

import {
  createModelProvider,
  deleteModelProvider,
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
import { Field, FieldDescription, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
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
import { useOptionalModel } from "@/context/ModelContext"
import { useTranslation } from "@/i18n"
import { SettingsModelOption } from "./SettingsModelOption"
import { cn } from "@/lib/utils"
import type {
  ModelProtocol,
  ModelProvider,
  ModelProviderId,
  SettingsModel,
} from "@/types/model"

const BUILTIN_PROVIDER_IDS = new Set([
  "deepseek",
  "dashscope",
  "openai",
  "anthropic",
  "gemini",
])

const SAFE_PROVIDER_ID_PATTERN = /^[A-Za-z0-9._-]+$/
const MAX_PROVIDER_ID_LENGTH = 64
const MAX_PROVIDER_NAME_LENGTH = 255

const providerLogos: Record<string, string> = {
  deepseek: deepseekLogo,
  dashscope: qwenLogo,
  qwen: qwenLogo,
  openai: chatgptLogo,
  chatgpt: chatgptLogo,
  gemini: geminiLogo,
  zhipu: zhipuLogo,
  glm: zhipuLogo,
  minimax: minimaxLogo,
  ollama: ollamaLogo,
  vllm: vllmLogo,
}

function isBuiltinProvider(provider: ModelProvider | undefined): boolean {
  if (!provider) return true
  return (
    Boolean(provider.api_key_env) ||
    BUILTIN_PROVIDER_IDS.has(provider.provider_id.toLowerCase())
  )
}

function validateProviderId(raw: string): "format" | "length" | null {
  if (!raw) return null
  if (raw.length > MAX_PROVIDER_ID_LENGTH) return "length"
  if (!SAFE_PROVIDER_ID_PATTERN.test(raw)) return "format"
  return null
}

function modelsEqual(left: SettingsModel[], right: SettingsModel[]): boolean {
  if (left.length !== right.length) return false
  return left.every((item, index) => {
    const other = right[index]
    return (
      item.model_id === other.model_id &&
      item.category === other.category &&
      item.capabilities.length === other.capabilities.length &&
      item.capabilities.every((cap, capIndex) => cap === other.capabilities[capIndex])
    )
  })
}

function isDraftDirty(draft: Draft, baseline: Draft): boolean {
  return (
    draft.base_url !== baseline.base_url ||
    draft.embedding_base_url !== baseline.embedding_base_url ||
    draft.rerank_base_url !== baseline.rerank_base_url ||
    draft.is_enabled !== baseline.is_enabled ||
    (draft.keyEdited && (draft.key.length > 0 || baseline.hasKey)) ||
    !modelsEqual(draft.models, baseline.models)
  )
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
  is_enabled: value.is_enabled,
  models: value.models.map((model) => ({
    model_id: model.model_id,
    category: model.category ?? "chat",
    capabilities: [...(model.capabilities ?? [])],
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
  reloadTrigger = 0,
  searchQuery = "",
  onLoadingChange,
}: {
  createOpen: boolean
  onCreateOpenChange: (open: boolean) => void
  reloadTrigger?: number
  searchQuery?: string
  onLoadingChange?: (loading: boolean) => void
}) {
  const { t, i18n } = useTranslation()
  const { accessToken } = useAuth()
  const modelContext = useOptionalModel()
  const [providers, setProviders] = useState<ModelProvider[]>([])
  const [selected, setSelected] = useState<ModelProviderId>("")
  const [dialogOpen, setDialogOpen] = useState(false)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [createForm, setCreateForm] = useState<CreateModelProviderRequest>(emptyCreateForm)
  const [creating, setCreating] = useState(false)
  const [draft, setDraft] = useState<Draft>(emptyDraft)
  const [baseline, setBaseline] = useState<Draft>(emptyDraft)
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false)
  const [listLoading, setListLoading] = useState(true)
  const [listError, setListError] = useState("")
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState(false)
  const [busy, setBusy] = useState<"save" | "discover" | "test" | "delete" | null>(null)
  const [candidates, setCandidates] = useState<SettingsModel[] | null>(null)
  const [chosen, setChosen] = useState<string[]>([])
  const [search, setSearch] = useState("")
  const [revealKey, setRevealKey] = useState(false)
  const [reloadKey, setReloadKey] = useState(0)
  const version = useRef(0)

  const provider = providers.find((item) => item.provider_id === selected)
  const blocked = detailLoading || detailError || busy !== null || !provider
  const imageModel = provider?.image_model_option
  const otherModels = draft.models.filter((model) => model.model_id !== imageModel)
  const isDirty = isDraftDirty(draft, baseline)
  const urlsChanged =
    draft.initialized &&
    (draft.base_url !== baseline.base_url ||
      draft.embedding_base_url !== baseline.embedding_base_url ||
      draft.rerank_base_url !== baseline.rerank_base_url)
  const requiresKeyReentry = urlsChanged && baseline.hasKey && !draft.key
  const canDeleteProvider = Boolean(provider && !isBuiltinProvider(provider))
  const protocolLabel = (protocol: ModelProtocol) =>
    protocol === "openai_compatible"
      ? t("OpenAI Compatible")
      : protocol === "anthropic"
        ? "Anthropic"
        : "Gemini"
  const providerIdIssue = validateProviderId(createForm.provider_id)
  const providerIdError =
    providerIdIssue === "length"
      ? t("Provider ID must be 64 characters or fewer")
      : providerIdIssue === "format"
        ? t("Provider ID can only contain letters, numbers, hyphens, underscores, and dots")
        : ""
  const filteredCandidates =
    candidates?.filter((model) =>
      model.model_id.toLowerCase().includes(search.toLowerCase())
    ) ?? []

  function edit(patch: Partial<Draft>) {
    if (!selected) return
    setDraft((previous) => ({ ...previous, ...patch }))
  }

  function closeProviderDialog() {
    if (busy !== null) return
    setDialogOpen(false)
    setCandidates(null)
    setDeleteConfirmOpen(false)
    setRevealKey(false)
    setDraft(emptyDraft())
    setBaseline(emptyDraft())
  }

  const loadDetail = useCallback(
    async (providerId: ModelProviderId) => {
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
        const fresh = providerDraft(value)
        setDraft(fresh)
        setBaseline(fresh)
        setProviders((previous) =>
          previous.map((item) =>
            item.provider_id === providerId ? value : item
          )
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
    setDraft(emptyDraft())
    setBaseline(emptyDraft())
    setDeleteConfirmOpen(false)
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
  }, [accessToken, i18n, reloadKey, reloadTrigger])

  useEffect(() => {
    onLoadingChange?.(listLoading)
    return () => {
      onLoadingChange?.(false)
    }
  }, [listLoading, onLoadingChange])

  function handleOpenProvider(providerId: ModelProviderId) {
    const target = providers.find((item) => item.provider_id === providerId)
    const fresh = target ? providerDraft(target) : emptyDraft()
    setSelected(providerId)
    setDraft(fresh)
    setBaseline(fresh)
    setRevealKey(false)
    setDetailError(false)
    setCandidates(null)
    setDeleteConfirmOpen(false)
    setAdvancedOpen(Boolean(fresh.embedding_base_url || fresh.rerank_base_url))
    setDialogOpen(true)
    if (!target) {
      void loadDetail(providerId)
    }
  }

  function request(): ModelSettingsRequest {
    return {
      base_url: draft.base_url,
      embedding_base_url: draft.embedding_base_url,
      rerank_base_url: draft.rerank_base_url,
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
    if (action === "save" && !isDirty) return
    const current = version.current
    const body = request()
    setBusy(action)
    try {
      if (action === "save") {
        const result = await saveModelProvider(selected, body)
        if (current !== version.current) return
        void modelContext?.refreshModels()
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
        const fresh = providerDraft(saved)
        setDraft(fresh)
        setBaseline(fresh)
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
            [...otherModels, ...result].map((model) => [model.model_id, model])
          ).values(),
        ])
        setChosen(otherModels.map((model) => model.model_id))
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

  async function handleDeleteProvider() {
    if (!selected || !canDeleteProvider || busy !== null) return
    const current = version.current
    const targetId = selected
    setBusy("delete")
    try {
      const result = await deleteModelProvider(targetId)
      if (current !== version.current) return
      void modelContext?.refreshModels()
      setProviders((previous) =>
        previous.filter((item) => item.provider_id !== targetId)
      )
      setDeleteConfirmOpen(false)
      setDialogOpen(false)
      setSelected("")
      setDraft(emptyDraft())
      setBaseline(emptyDraft())
      if (result.cache_refreshed) toast.success(t("Provider deleted"))
      else toast.warning(t("Saved, but refreshing the model cache failed"))
    } catch (error) {
      if (current === version.current) {
        toast.error(error instanceof Error ? error.message : t("Operation failed"))
      }
    } finally {
      if (current === version.current) setBusy(null)
    }
  }

  async function handleCreateProvider() {
    if (creating) return
    if (providerIdError) {
      toast.error(providerIdError)
      return
    }
    const providerId = createForm.provider_id.trim()
    const name = createForm.name.trim()
    const baseUrl = createForm.base_url.trim()
    if (!providerId || !name || !baseUrl) {
      toast.error(t("Provider ID, display name, and base URL are required"))
      return
    }
    if (name.length > MAX_PROVIDER_NAME_LENGTH) {
      toast.error(t("Operation failed"))
      return
    }
    setCreating(true)
    try {
      const result = await createModelProvider({
        ...createForm,
        provider_id: providerId,
        name,
        base_url: baseUrl,
        embedding_base_url: createForm.embedding_base_url.trim(),
        rerank_base_url: createForm.rerank_base_url.trim(),
      })
      void modelContext?.refreshModels()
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
        className="flex max-h-[min(680px,calc(100dvh-48px))] w-[calc(100vw-32px)] max-w-md flex-col gap-0 overflow-hidden p-0"
      >
        <DialogHeader className="shrink-0 border-b border-border px-6 py-4 pr-12">
          <DialogTitle className="text-base font-semibold">{t("Add provider")}</DialogTitle>
          <DialogDescription className="sr-only">{t("Add provider")}</DialogDescription>
        </DialogHeader>
        <form
          className="flex min-h-0 flex-1 flex-col"
          onSubmit={(event) => {
            event.preventDefault()
            void handleCreateProvider()
          }}
        >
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
                      maxLength={MAX_PROVIDER_ID_LENGTH}
                      aria-invalid={Boolean(providerIdError) || undefined}
                      disabled={creating}
                      placeholder="custom-provider"
                      autoComplete="off"
                      spellCheck={false}
                    />
                  </InputGroup>
                  {providerIdError && <FieldError>{providerIdError}</FieldError>}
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
                      maxLength={MAX_PROVIDER_NAME_LENGTH}
                      disabled={creating}
                      placeholder="Custom Provider"
                      autoComplete="off"
                    />
                  </InputGroup>
                </Field>
              </div>
              <Field>
                <FieldLabel htmlFor="create-provider-protocol">{t("Protocol")}</FieldLabel>
                <Select
                  value={createForm.protocol}
                  onValueChange={(value) => {
                    if (value) {
                      setCreateForm((prev) => ({ ...prev, protocol: value as ModelProtocol }))
                    }
                  }}
                  disabled={creating}
                >
                  <SelectTrigger id="create-provider-protocol" className="w-full">
                    <SelectValue>{protocolLabel(createForm.protocol)}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="openai_compatible">{t("OpenAI Compatible")}</SelectItem>
                    <SelectItem value="anthropic">Anthropic</SelectItem>
                    <SelectItem value="gemini">Gemini</SelectItem>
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
            <Button
              type="submit"
              disabled={creating || Boolean(providerIdError)}
            >
              {creating ? (
                <>
                  <Spinner aria-hidden="true" className="motion-reduce:animate-none" />
                  {t("Creating...")}
                </>
              ) : (
                t("Create")
              )}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )

  if (listLoading) {
    return (
      <>
        {createProviderDialog}
        <div
          className="flex min-h-60 items-center justify-center gap-2 text-sm text-muted-foreground"
          role="status"
        >
          <Spinner className="size-5 motion-reduce:animate-none" />
          {t("Loading...")}
        </div>
      </>
    )
  }

  if (listError) {
    return (
      <>
        {createProviderDialog}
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
      </>
    )
  }

  const query = searchQuery.trim().toLowerCase()
  const visibleProviders = providers.filter((item) =>
    item.name.toLowerCase().includes(query) || item.provider_id.toLowerCase().includes(query)
  )

  if (!visibleProviders.length) {
    return (
      <>
        {createProviderDialog}
        <Empty className="min-h-60">
          <EmptyMedia>
            <Bot aria-hidden="true" />
          </EmptyMedia>
          <EmptyTitle>{t(query ? "No matching providers" : "No models available")}</EmptyTitle>
        </Empty>
      </>
    )
  }

  return (
    <>
      {createProviderDialog}
      <section className="space-y-3" aria-labelledby="model-providers-heading">
        <h2
          id="model-providers-heading"
          className="flex items-center gap-2 text-xs font-medium tracking-wide text-muted-foreground"
        >
          <span>{t("Model providers")}</span>
          <Badge variant="secondary" className="rounded-md px-1.5 font-normal tabular-nums">
            {visibleProviders.length}
          </Badge>
        </h2>
        <ul
          aria-label={t("Model providers")}
          className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,320px),1fr))] gap-4"
        >
          {visibleProviders.map((item) => {
            const isEnabled = item.is_enabled
            const hasKey = item.has_api_key
            const models = item.models ?? []
            const previewModels = models.slice(0, 2)
            const remainingCount = models.length - previewModels.length

            return (
              <li key={item.provider_id} className="h-full">
                <article aria-label={item.name} className="h-full">
                  <Card className="relative h-full cursor-pointer p-4 hover:border-input hover:bg-muted">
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
                      className="absolute inset-0 z-10 h-full w-full border-0 p-0 hover:bg-transparent focus-visible:ring-inset"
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
          if (!open) closeProviderDialog()
        }}
      >
        <SheetContent
          side="right"
          showCloseButton={false}
          className="gap-0 rounded-none data-[side=right]:w-full data-[side=right]:max-w-[30rem]"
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
                    onClick={() => void loadDetail(selected)}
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
                {requiresKeyReentry && (
                  <FieldDescription>
                    {t("Changing the service URL requires re-entering the API key.")}
                  </FieldDescription>
                )}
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

              {imageModel && (
                <SettingsModelOption
                  model={{ model_id: imageModel, category: "image", capabilities: [] }}
                  isSelected={draft.models.some((model) => model.model_id === imageModel && model.category === "image")}
                  isDisabled={blocked || draft.base_url !== baseline.base_url}
                  onSelectedChange={(checked) => edit({
                    models: checked
                      ? [...otherModels, { model_id: imageModel, category: "image", capabilities: [] }]
                      : otherModels,
                  })}
                />
              )}
              {otherModels.length ? (
                <ScrollArea className="max-h-60">
                  <ItemGroup aria-label={t("Configured models")} className="gap-2 pr-2">
                    {otherModels.map((model) => (
                      <SettingsModelOption
                        key={model.model_id}
                        model={model}
                        isDisabled={blocked}
                      />
                    ))}
                  </ItemGroup>
                </ScrollArea>
              ) : !imageModel && (
                <p className="rounded-lg border border-dashed border-border px-4 py-6 text-center text-xs text-muted-foreground">
                  {t("No models available")}
                </p>
              )}
            </div>

            {canDeleteProvider && (
              <div className="flex items-center justify-between gap-3 border-t border-border pt-5">
                <p className="text-xs text-muted-foreground">
                  {t("Remove this custom provider and its configuration.")}
                </p>
                <Button
                  type="button"
                  variant="destructive"
                  size="sm"
                  disabled={busy !== null}
                  onClick={() => setDeleteConfirmOpen(true)}
                >
                  <Trash2 className="size-3.5" aria-hidden />
                  {t("Delete provider")}
                </Button>
              </div>
            )}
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
                onClick={closeProviderDialog}
              >
                {t("Cancel")}
              </Button>
              <Button
                type="button"
                disabled={blocked || !isDirty}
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
        <DialogContent className="max-w-md p-5">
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
                  models: [
                    ...(candidates ?? []).filter((model) => chosen.includes(model.model_id)),
                    ...draft.models.filter((model) => model.model_id === imageModel),
                  ],
                })
                setCandidates(null)
              }}
            >
              {t("Confirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog
        open={deleteConfirmOpen}
        onOpenChange={(open) => {
          if (busy === "delete") return
          setDeleteConfirmOpen(open)
        }}
      >
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>{t("Delete provider")}</DialogTitle>
            <DialogDescription className="break-words">
              {t("Delete {{name}}?", { name: provider?.name ?? selected })}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              type="button"
              variant="ghost"
              disabled={busy === "delete"}
              onClick={() => setDeleteConfirmOpen(false)}
            >
              {t("Cancel")}
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={busy === "delete"}
              onClick={() => void handleDeleteProvider()}
            >
              {busy === "delete" ? (
                <>
                  <Spinner aria-hidden />
                  {t("Processing...")}
                </>
              ) : (
                t("Delete")
              )}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
