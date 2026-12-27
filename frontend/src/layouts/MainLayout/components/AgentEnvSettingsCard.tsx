import { useEffect, useRef, useState } from "react";
import { Pencil, Plus, RefreshCw, Trash2, Undo2 } from "lucide-react";

import {
  getAgentEnvironment,
  saveAgentEnvironment,
  verifyAgentEnvironment,
  type AgentEnvironment,
  type EnvironmentVerification,
} from "@/api/agent-env";
import { ApiError } from "@/api/client";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { FieldDescription, FieldError } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/context/AuthContext";
import { useTranslation } from "@/i18n";

type Row = { id: number; stored: boolean; name: string; value: string | null };

function maskedRows(saved: AgentEnvironment): Row[] {
  return saved.names.map((name, id) => ({ name, id, stored: true, value: null }));
}

function validate(rows: Row[]) {
  const names = new Set<string>();
  for (const row of rows) {
    if (!/^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(row.name)) {
      return "Use up to 128 letters, digits or underscores. Start with a letter or underscore.";
    }
    if (names.has(row.name)) return "Variable names must be unique.";
    if (row.value && (row.value.includes("\0") || Array.from(row.value).length > 32768)) {
      return "Values must be at most 32,768 characters without null bytes.";
    }
    names.add(row.name);
  }
}

export function AgentEnvSettingsCard() {
  const { accessToken } = useAuth();
  const { t, i18n } = useTranslation();
  const [saved, setSaved] = useState<AgentEnvironment>();
  const [rows, setRows] = useState<Row[]>([]);
  const [verification, setVerification] = useState<EnvironmentVerification>();
  const [attempt, setAttempt] = useState(0);
  const [status, setStatus] = useState<"loading" | "ready" | "saving" | "saved" | "verifying">("loading");
  const [error, setError] = useState("");
  const nextId = useRef(200);
  const probe = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!accessToken) return;
    const controller = new AbortController();
    setStatus("loading");
    setSaved(undefined);
    setRows([]);
    setError("");
    setVerification(undefined);
    getAgentEnvironment(accessToken, controller.signal).then((data) => {
      if (controller.signal.aborted) return;
      setSaved(data);
      setRows(maskedRows(data));
      setStatus("ready");
    }).catch(() => {
      if (controller.signal.aborted) return;
      setError("Unable to load environment variables.");
      setStatus("ready");
    });
    return () => {
      controller.abort();
      probe.current?.abort();
    };
  }, [accessToken, attempt]);

  const busy = status === "loading" || status === "saving";
  const dirty = saved && (saved.names.length !== rows.length || rows.some((row) => row.value !== null));
  const validation = validate(rows);

  function edit(next: Row[]) {
    probe.current?.abort();
    setRows(next);
    setStatus("ready");
    setVerification(undefined);
    setError("");
  }

  function update(row: Row, patch: Partial<Row>) {
    edit(rows.map((item) => item.id === row.id ? { ...row, ...patch } : item));
  }

  async function save() {
    if (!accessToken || !saved || !dirty || busy || validation) return;
    setStatus("saving");
    setError("");
    try {
      const env = Object.fromEntries(rows.map(({ name, value }) => [name, value]));
      const data = await saveAgentEnvironment(accessToken, saved.revision, env);
      setRows(maskedRows(data));
      setSaved(data);
      setStatus("saved");
    } catch (reason) {
      const code = reason instanceof ApiError ? reason.status : 0;
      if (reason instanceof ApiError && code === 409 && !reason.data) setError("Your session changed. Reload before trying again.");
      else if (code === 409) setError("Variables changed. Discard edits and refresh.");
      else if (code === 422) setError("Check for reserved system names or more than 128 KiB of variables.");
      else if (code === 503) setError("Credential encryption is unavailable. Contact an administrator.");
      else setError("Unable to save environment variables.");
      setStatus("ready");
    }
  }

  async function verify() {
    if (!accessToken || !saved || dirty || busy || status === "verifying") return;
    const controller = new AbortController();
    probe.current = controller;
    setVerification(undefined);
    setError("");
    setStatus("verifying");
    try {
      const result = await verifyAgentEnvironment(accessToken, controller.signal);
      if (controller.signal.aborted) return;
      if (result.revision !== saved.revision) setError("Variables changed. Refresh before verifying.");
      else setVerification(result);
    } catch (reason) {
      if (!controller.signal.aborted) {
        setError(reason instanceof ApiError && reason.status === 409
          ? "Variables changed. Refresh before verifying."
          : "Unable to verify. Check the sandbox and try again.");
      }
    } finally {
      if (!controller.signal.aborted) setStatus("ready");
    }
  }

  if (!accessToken) return <FieldDescription>{t("Please log in to continue")}</FieldDescription>;
  return (
    <div className="grid min-w-0 gap-4">
      <FieldDescription>
        {t("New runs use your saved variables. Sandbox commands can read their values. Use limited credentials.")}
      </FieldDescription>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" disabled={busy || !saved || rows.length >= 200}
          onClick={() => edit([...rows, { id: nextId.current++, stored: false, name: "", value: "" }])}>
          <Plus aria-hidden="true" />{t("Add variable")}
        </Button>
        <Button variant="ghost" size="icon" aria-label={t("Refresh")} title={t("Refresh")}
          disabled={busy || dirty || status === "verifying"} onClick={() => setAttempt(attempt + 1)}>
          <RefreshCw aria-hidden="true" className={status === "loading" ? "motion-safe:animate-spin" : ""} />
        </Button>
        <Button variant="outline" className="ml-auto" disabled={busy || dirty || !saved?.names.length || status === "verifying"}
          onClick={() => void verify()}>
          {t(status === "verifying" ? "Verifying…" : "Verify settings")}
        </Button>
        <Button disabled={busy || !dirty || !!validation} onClick={() => void save()}>
          {t(status === "saving" ? "Saving…" : "Save settings")}
        </Button>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground" role="status">
        {status === "loading" && t("Loading…")}
        {status === "saved" && t("Saved")}
        {dirty && saved && (
          <>
            <span>{t("Save your changes before verifying.")}</span>
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => edit(maskedRows(saved))}>{t("Discard edits")}</Button>
          </>
        )}
        {verification && t("Checked at {{time}} for this command only.", {
          time: new Date(verification.verified_at).toLocaleString(i18n.language),
        })}
        {saved && !rows.length && <span>{t("No environment variables.")}</span>}
      </div>
      {(error || validation) && <FieldError>{t(error || validation || "")}</FieldError>}
      {rows.length > 0 && (
        <ul className="min-w-0 divide-y divide-border rounded-lg border border-border bg-card">
          {rows.map((row, index) => {
            const matches = verification?.matches[row.name];
            const masked = row.value === null;
            const variable = row.name || String(index + 1);
            return (
              <li key={row.id} className="flex min-w-0 items-center gap-2 p-3 @max-[480px]:flex-wrap">
                <Input aria-label={t("Variable name {{index}}", { index: index + 1 })} placeholder={t("Variable name")}
                  className="flex-1 font-mono @max-[480px]:basis-full" autoComplete="off" spellCheck={false}
                  disabled={busy} readOnly={row.stored} value={row.name} onChange={(event) => update(row, { name: event.target.value })} />
                <Input aria-label={t("Value for {{variable}}", { variable })} type="password" autoComplete="new-password"
                  placeholder={masked ? "••••••••" : t("Variable value")} className="flex-1" readOnly={masked} disabled={busy}
                  value={row.value ?? ""} onChange={(event) => update(row, { value: event.target.value })} />
                {typeof matches === "boolean" && (
                  <Badge variant={matches ? "secondary" : "destructive"}>{t(matches ? "In effect" : "Not in effect")}</Badge>
                )}
                {row.stored && (
                  <Button variant="ghost" size="icon-sm" disabled={busy} onClick={() => update(row, { value: masked ? "" : null })}
                    aria-label={t(masked ? "Replace {{variable}}" : "Keep saved {{variable}}", { variable })}>
                    {masked ? <Pencil aria-hidden="true" /> : <Undo2 aria-hidden="true" />}
                  </Button>
                )}
                <Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("Remove variable {{variable}}", { variable })}
                  onClick={() => edit(rows.filter((item) => item.id !== row.id))}>
                  <Trash2 aria-hidden="true" />
                </Button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
