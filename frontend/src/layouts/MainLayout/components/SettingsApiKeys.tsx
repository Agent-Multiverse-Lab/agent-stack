import { useEffect, useState, type SubmitEvent } from "react";
import { CopyIcon, KeyRoundIcon, PencilIcon, PlusIcon, RefreshCwIcon } from "lucide-react";

import {
  createPersonalKey, listPersonalKeys, revokePersonalKey, updatePersonalKey,
  type KeyAccess, type PersonalKey,
} from "@/api/personal-keys";
import { getAccessToken } from "@/api/session";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { useAuth } from "@/context/AuthContext";
import { useTranslation } from "@/i18n";

const scopes = {
  agents: "Public agent directory",
  knowledge: "Personal knowledge search",
} as const;

type Action = { kind: "create"; requestId: string } | { kind: "edit" | "revoke"; key: PersonalKey };

export function SettingsApiKeys() {
  const { t } = useTranslation();
  const { accessToken } = useAuth();
  const [sessionChanged, setSessionChanged] = useState(false);

  useEffect(() => {
    function checkSession() {
      if (getAccessToken() !== accessToken) setSessionChanged(true);
    }
    window.addEventListener("storage", checkSession);
    return () => window.removeEventListener("storage", checkSession);
  }, [accessToken]);

  if (!accessToken || sessionChanged || getAccessToken() !== accessToken) {
    return <FieldError>{t("Your session changed. Reload before trying again.")}</FieldError>;
  }

  return <KeyList token={accessToken} />;
}

function KeyList({ token }: { token: string }) {
  const { t, i18n } = useTranslation();
  const [keys, setKeys] = useState<PersonalKey[]>();
  const [revision, setRevision] = useState(0);
  const [failed, setFailed] = useState(false);
  const [updating, setUpdating] = useState(false);
  const [updateFailed, setUpdateFailed] = useState(false);
  const [action, setAction] = useState<Action>();
  const format = new Intl.DateTimeFormat(i18n.resolvedLanguage, { dateStyle: "medium", timeStyle: "short" });

  useEffect(() => {
    const controller = new AbortController();
    listPersonalKeys(token, controller.signal).then(
      (data) => { if (!controller.signal.aborted) setKeys(data); },
      () => { if (!controller.signal.aborted) setFailed(true); },
    );
    return () => controller.abort();
  }, [token, revision]);

  function reload() {
    setKeys(undefined);
    setFailed(false);
    setUpdateFailed(false);
    setRevision((value) => value + 1);
  }

  async function toggle(key: PersonalKey) {
    setUpdating(true);
    setUpdateFailed(false);
    try {
      const saved = await updatePersonalKey(token, key.id, { is_enabled: !key.is_enabled });
      setKeys((items) => items?.map((item) => item.id === saved.id ? saved : item));
    } catch {
      setUpdateFailed(true);
    } finally {
      setUpdating(false);
    }
  }

  return (
    <div className="grid gap-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 flex-1 basis-64">
          <FieldDescription>{t("Use a separate key for each integration. Changing your password invalidates these keys.")}</FieldDescription>
          <code className="mt-1 block text-xs wrap-anywhere text-muted-foreground select-text">Authorization: Bearer &lt;API_KEY&gt;</code>
        </div>
        <div className="flex gap-2">
          <Button variant="outline" size="icon" aria-label={t("Refresh")} onClick={reload} disabled={updating || (!keys && !failed)}>
            <RefreshCwIcon aria-hidden="true" />
          </Button>
          <Button onClick={() => setAction({ kind: "create", requestId: crypto.randomUUID() })} disabled={!keys || updating}>
            <PlusIcon aria-hidden="true" />{t("Create API key")}
          </Button>
        </div>
      </div>
      {updateFailed && <FieldError>{t("Could not update the key. Refresh and try again.")}</FieldError>}
      {failed ? (
        <FieldError>{t("Could not load API keys.")} <Button variant="outline" size="sm" onClick={reload}>{t("Retry")}</Button></FieldError>
      ) : !keys ? (
        <p role="status" className="text-muted-foreground">{t("Loading…")}</p>
      ) : !keys.length ? (
        <p role="status" className="grid justify-items-center gap-3 py-12 text-muted-foreground">
          <KeyRoundIcon className="size-6" aria-hidden="true" />{t("No API keys yet.")}
        </p>
      ) : (
        <ul className="min-w-0 divide-y border-t">
          {keys.map((key) => {
            const expired = !!key.expires_at && Date.parse(key.expires_at) <= Date.now();
            return (
              <li key={key.id} className="grid gap-2 py-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="font-medium wrap-anywhere">{key.name}</span>
                    <code className="rounded bg-muted px-1.5 py-0.5 text-xs text-muted-foreground select-text">{key.key_prefix}…</code>
                  </div>
                  <div className="flex items-center gap-2 text-xs">
                    <span>{t(expired ? "Expired" : key.is_enabled ? "Enabled" : "Disabled")}</span>
                    <Switch checked={key.is_enabled && !expired} disabled={updating || expired}
                      aria-label={t("Enable key {{name}}", { name: key.name })} onCheckedChange={() => void toggle(key)} />
                  </div>
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="flex items-center gap-1">
                    {t(scopes[key.access_level])}
                    <Button size="icon-xs" variant="ghost" disabled={updating || expired}
                      aria-label={t("Change access for {{name}}", { name: key.name })}
                      onClick={() => setAction({ kind: "edit", key })}><PencilIcon aria-hidden="true" /></Button>
                  </span>
                  <Button variant="destructive" size="sm" disabled={updating} aria-label={t("Revoke key {{name}}", { name: key.name })}
                    onClick={() => setAction({ kind: "revoke", key })}>{t("Revoke")}</Button>
                </div>
                <div className="flex flex-wrap gap-x-6 gap-y-1 text-xs text-muted-foreground tabular-nums">
                  <span>{t("Last used")} · {key.last_used_at ? format.format(new Date(key.last_used_at)) : t("Not used yet")}</span>
                  <span>{t("Expires")} · {key.expires_at ? format.format(new Date(key.expires_at)) : t("No expiration")}</span>
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {action && <KeyDialog action={action} token={token} onSaved={reload} onClose={() => setAction(undefined)} />}
    </div>
  );
}

function defaultExpiration() {
  const date = new Date();
  date.setDate(date.getDate() + 30);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

function KeyDialog({ action, token, onSaved, onClose }: {
  action: Action;
  token: string;
  onSaved: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [name, setName] = useState("");
  const [access, setAccess] = useState<KeyAccess>(action.kind === "create" ? "agents" : action.key.access_level);
  const [expiry, setExpiry] = useState(defaultExpiration);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [secret, setSecret] = useState("");
  const [copied, setCopied] = useState(false);
  const revoking = action.kind === "revoke";
  const title = revoking ? "Revoke this API key?" : action.kind === "create" ? "Create API key" : "Change access";
  const description = revoking ? "Requests using this key will fail immediately. This cannot be undone."
    : action.kind === "create" ? "Choose one permission. This key cannot manage your account or send messages."
      : "Changes take effect immediately for anyone holding this key.";

  async function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    if (action.kind === "create" && expiry && !(Date.parse(expiry) > Date.now())) {
      setError("Choose a future expiration time.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      if (action.kind === "create") {
        const created = await createPersonalKey(token, {
          name: name.trim(), request_id: action.requestId, access_level: access,
          expires_at: expiry ? new Date(expiry).toISOString() : null,
        });
        if (getAccessToken() !== token) {
          onClose();
          return;
        }
        setSecret(created.secret);
      } else if (action.kind === "edit") {
        await updatePersonalKey(token, action.key.id, { access_level: access });
      } else {
        await revokePersonalKey(token, action.key.id);
      }
      onSaved();
      if (action.kind !== "create") onClose();
    } catch {
      setError(action.kind === "create"
        ? "Could not confirm creation. Refresh the list and revoke any key you did not save."
        : "Could not update the key. Refresh and try again.");
    } finally {
      setSaving(false);
    }
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(secret);
      setCopied(true);
      setError("");
    } catch {
      setError("Select the key and copy it manually.");
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !saving) onClose(); }}>
      <DialogContent showCloseButton={false} forceRenderOverlay overlayClassName="z-[110]"
        className="z-[111] max-h-[90dvh] w-[90vw] max-w-md overflow-auto">
        {secret ? (
          <>
            <DialogTitle>{t("API key created")}</DialogTitle>
            <DialogDescription>{t("Copy this key now. You cannot view it again after closing.")}</DialogDescription>
            <code className="rounded-lg bg-muted p-3 break-all select-all">{secret}</code>
            {error && <FieldError>{t(error)}</FieldError>}
            <DialogFooter>
              <Button variant="outline" onClick={onClose}>{t("Close")}</Button>
              <Button onClick={() => void copy()}><CopyIcon aria-hidden="true" />{t(copied ? "API key copied" : "Copy")}</Button>
            </DialogFooter>
          </>
        ) : (
          <form onSubmit={submit} className="grid min-w-0 gap-4">
            <DialogTitle>{t(title)}</DialogTitle>
            <DialogDescription>{t(description)}</DialogDescription>
            {action.kind === "create" ? (
              <Field>
                <FieldLabel htmlFor="api-key-name">{t("API key name")}</FieldLabel>
                <Input id="api-key-name" autoFocus required maxLength={80} autoComplete="off" disabled={saving}
                  value={name} onChange={(event) => setName(event.target.value)} />
              </Field>
            ) : (
              <p className="wrap-anywhere">{action.key.name} · <code>{action.key.key_prefix}…</code></p>
            )}
            {!revoking && (
              <Field>
                <FieldLabel htmlFor="api-key-access">{t("Key access")}</FieldLabel>
                <Select value={access} disabled={saving} onValueChange={(value) => { if (value) setAccess(value); }}>
                  <SelectTrigger id="api-key-access" aria-label={t("Key access")}><SelectValue>{t(scopes[access])}</SelectValue></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="agents">{t(scopes.agents)}</SelectItem>
                    <SelectItem value="knowledge">{t(scopes.knowledge)}</SelectItem>
                  </SelectContent>
                </Select>
                {access === "knowledge" && (
                  <FieldDescription>{t("Searches active personal bases only. Queries may use configured external services.")}</FieldDescription>
                )}
                <code className="text-xs whitespace-pre-line wrap-anywhere text-muted-foreground select-text">
                  {access === "agents" ? "GET /api/v1/agents/" : "GET /api/v1/knowledge/tools/list_kbs\nPOST /api/v1/knowledge/tools/query_kb"}
                </code>
              </Field>
            )}
            {action.kind === "create" && (
              <Field>
                <FieldLabel htmlFor="api-key-expiry">{t("Expires")}</FieldLabel>
                <Input id="api-key-expiry" type="datetime-local" disabled={saving} value={expiry}
                  onChange={(event) => setExpiry(event.target.value)} />
                <FieldDescription>{t("Local time. Clear this field for no expiration.")}</FieldDescription>
              </Field>
            )}
            {error && <FieldError>{t(error)}</FieldError>}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={onClose} disabled={saving}>{t("Cancel")}</Button>
              <Button type="submit" variant={revoking ? "destructive" : "default"}
                disabled={saving || (action.kind === "create" ? !name.trim() : !revoking && access === action.key.access_level)}>
                {t(saving ? "Saving..." : revoking ? "Revoke" : action.kind === "create" ? "Create" : "Save changes")}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
