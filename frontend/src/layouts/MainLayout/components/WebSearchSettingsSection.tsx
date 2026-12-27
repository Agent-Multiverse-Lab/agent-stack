import { useEffect, useState } from "react";
import { ApiError } from "@/api/client";
import {
  getWebSettings, saveWebDefault, saveWebKey, testWebProvider,
  type WebOperation, type WebProvider, type WebProviderId, type WebSettings,
} from "@/api/web-search";
import { Button } from "@/components/ui/button";
import { FieldDescription, FieldError } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useTranslation } from "@/i18n";
import { SettingsFields, SettingsRow } from "./SettingsFields";

const operations = ["search", "fetch"] as const;

function errorMessage(error: unknown, fallback: string) {
  return error instanceof ApiError && [422, 502].includes(error.status) ? error.message : fallback;
}

export function WebSearchSettingsSection() {
  const { t } = useTranslation();
  const [settings, setSettings] = useState<WebSettings>();
  const [attempt, setAttempt] = useState(0);
  const [editing, setEditing] = useState<WebProviderId>();
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    getWebSettings(controller.signal).then((result) => {
      if (!controller.signal.aborted) setSettings(result);
    }).catch(() => {
      if (!controller.signal.aborted) setError(t("Unable to load web search settings."));
    });
    return () => controller.abort();
  }, [attempt, t]);

  function edit(id?: WebProviderId) {
    setEditing(id);
    setSaved(false);
    setError("");
  }

  async function save(action: () => Promise<WebSettings>) {
    setSaving(true);
    setSaved(false);
    setError("");
    try {
      setSettings(await action());
      setEditing(undefined);
      setSaved(true);
    } catch (reason) {
      setError(errorMessage(reason, t("Unable to save web search settings.")));
    } finally {
      setSaving(false);
    }
  }

  if (!settings) {
    return error ? (
      <div className="flex items-center gap-2">
        <FieldError>{error}</FieldError>
        <Button variant="outline" size="sm" onClick={() => {
          setError("");
          setAttempt((number) => number + 1);
        }}>{t("Retry")}</Button>
      </div>
    ) : <FieldDescription role="status">{t("Loading…")}</FieldDescription>;
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">{t("Default services")}</h3>
        <span className="text-xs text-muted-foreground" role="status">
          {saving ? t("Saving...") : saved ? t("Saved") : ""}
        </span>
      </div>
      <SettingsFields>
        {operations.map((operation) => {
          const { selected, effective } = settings[operation];
          const choices = settings.providers.filter((item) => operation === "search" || item.supports_fetch);
          const active = choices.find((item) => item.id === effective);
          const label = t(operation === "search" ? "Search provider" : "Page extraction provider");
          const id = "web-default-" + operation;
          return (
            <SettingsRow
              key={id}
              id={id}
              label={label}
              description={t(operation === "search" ? "Find public web pages by keyword." : "Read the text of a public page.")}
              error={active?.source === "none" ? t("Choose another provider or configure its key.") : undefined}
            >
              <Select<WebProviderId | "auto">
                value={selected ?? "auto"}
                disabled={saving || Boolean(editing)}
                onValueChange={(value) => {
                  if (value) void save(() => saveWebDefault(operation, value === "auto" ? null : value));
                }}
              >
                <SelectTrigger className="w-full max-w-[260px]" id={id} aria-label={label} aria-describedby={id + "-help"}>
                  <SelectValue>
                    {!active ? t("Not configured") : selected ? t(active.name) : t("Automatic · {{name}}", { name: t(active.name) })}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="auto">{t("Automatic")}</SelectItem>
                  {choices.map((item) => (
                    <SelectItem key={item.id} value={item.id} disabled={item.source === "none"}>{t(item.name)}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </SettingsRow>
          );
        })}
      </SettingsFields>
      {error && <FieldError>{error}</FieldError>}
      <h3 className="mt-2 text-sm font-semibold">{t("Provider keys")}</h3>
      <FieldDescription>{t("These settings apply to everyone. Tests use the provider’s quota and do not save changes.")}</FieldDescription>
      <SettingsFields>
        {settings.providers.map((provider) => (
          <ProviderKey
            key={provider.id + (editing === provider.id ? "-edit" : "")}
            provider={provider}
            editing={editing === provider.id}
            disabled={saving || Boolean(editing && editing !== provider.id)}
            onEdit={edit}
            onSave={(key) => void save(() => saveWebKey(provider.id, key))}
          />
        ))}
      </SettingsFields>
    </div>
  );
}

type ProbeResult = { state: "Testing…" | "Passed" | "Failed"; error?: string };

function ProviderKey({ provider, editing, disabled, onEdit, onSave }: {
  provider: WebProvider;
  editing: boolean;
  disabled: boolean;
  onEdit: (id?: WebProviderId) => void;
  onSave: (key: string) => void;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [results, setResults] = useState<Partial<Record<WebOperation, ProbeResult>>>({});
  const testing = Object.values(results).some((item) => item.state === "Testing…");
  const name = t(provider.name);
  const stored = provider.source === "database";
  const hasKey = editing ? Boolean(draft.trim()) : provider.source !== "none";
  const keyLabel = t("{{name}} API key", { name });
  const source = stored ? "•••••••• · " + t("Saved key")
    : provider.source === "environment" ? t("Using {{variable}}", { variable: provider.environment }) : t("Not configured");

  function reset(value = "") {
    setDraft(value);
    setConfirm(false);
    setResults({});
  }

  async function probe(operation: WebOperation) {
    const put = (result: ProbeResult) => setResults((current) => ({ ...current, [operation]: result }));
    put({ state: "Testing…" });
    try {
      const result = await testWebProvider(provider.id, operation, editing ? draft.trim() : undefined);
      put({ state: result.passed ? "Passed" : "Failed" });
    } catch (reason) {
      put({ state: "Failed", error: errorMessage(reason, "") });
    }
  }

  return (
    <section aria-label={name} className="flex min-w-0 flex-col gap-2 px-4 py-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h4 className="text-[13px] font-medium">{name}</h4>
          <FieldDescription>
            {t(provider.supports_fetch ? "Search and page extraction" : "Search only")}
            {provider.id === "tavily" && (
              <a className="ml-2 underline" href="https://docs.tavily.com/documentation/api-credits"
                target="_blank" rel="noopener noreferrer">{t("Tavily pricing")}</a>
            )}
          </FieldDescription>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" disabled={disabled || testing || !hasKey} onClick={() => {
            void probe("search");
            if (provider.supports_fetch) void probe("fetch");
          }}>{t("Test connection")}</Button>
          {editing ? (
            <>
              <Button variant="ghost" size="sm" disabled={disabled || testing}
                onClick={() => { reset(); onEdit(); }}>{t("Cancel")}</Button>
              <Button size="sm" variant={hasKey || !stored ? "default" : "destructive"}
                disabled={disabled || testing || (!hasKey && !stored)}
                onClick={() => {
                  if (!hasKey && !confirm) return setConfirm(true);
                  onSave(draft.trim());
                }}>
                {t(hasKey || !stored ? "Save" : confirm ? "Confirm removal" : "Clear saved key")}
              </Button>
            </>
          ) : (
            <Button variant="ghost" size="sm" disabled={disabled || testing}
              onClick={() => { reset(); onEdit(provider.id); }}>{t("Edit")}</Button>
          )}
        </div>
      </div>
      {editing ? (
        <>
          <Input type="password" aria-label={keyLabel} value={draft} autoComplete="new-password"
            disabled={disabled || testing} placeholder={provider.environment} maxLength={4096}
            onChange={(event) => reset(event.target.value)} />
          {stored && <FieldDescription>{t("Leave blank to remove the saved key and use {{variable}} if set.", {
            variable: provider.environment,
          })}</FieldDescription>}
        </>
      ) : <Input disabled value={source} aria-label={keyLabel} />}
      {Object.keys(results).length > 0 && (
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground" role="status">
          {operations.map((operation) => {
            const result = results[operation];
            if (!result) return null;
            return (
              <span key={operation} className={result.state === "Failed" ? "text-destructive" : undefined}>
                {t(operation === "search" ? "Search" : "Page extraction")} · {t(result.state)}
                {result.error && " · " + result.error}
              </span>
            );
          })}
        </div>
      )}
    </section>
  );
}
