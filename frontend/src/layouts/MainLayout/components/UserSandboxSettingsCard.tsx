import { useEffect, useMemo, useState } from "react";

import { sandboxSettingsClient, type SandboxSettings, type SandboxSettingsClient } from "@/api/sandbox-settings";
import { Button } from "@/components/ui/button";
import { FieldDescription, FieldError } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/context/AuthContext";
import { useTranslation } from "@/i18n";
import { SettingsFields, SettingsRow } from "./SettingsFields";
import { UserSandboxStatus } from "./UserSandboxStatus";

export function UserSandboxSettingsCard() {
  const { accessToken } = useAuth();
  const { t } = useTranslation();
  const client = useMemo(() => accessToken && sandboxSettingsClient(accessToken), [accessToken]);
  if (!client) return <FieldError>{t("Please log in to continue")}</FieldError>;
  return (
    <div className="space-y-6">
      <UserSandboxStatus client={client} />
      <Preferences client={client} />
    </div>
  );
}

function Preferences({ client }: { client: SandboxSettingsClient }) {
  const { t } = useTranslation();
  const [settings, setSettings] = useState<SandboxSettings>();
  const [draft, setDraft] = useState({ execute_seconds: "", idle_seconds: "" });
  const [attempt, setAttempt] = useState(0);
  const [phase, setPhase] = useState<"loading" | "ready" | "saving" | "saved" | "error">("loading");

  function display(value: SandboxSettings) {
    setSettings(value);
    setDraft({ execute_seconds: String(value.execute_seconds), idle_seconds: String(value.idle_seconds ?? "") });
  }

  useEffect(() => {
    const controller = new AbortController();
    client.get(controller.signal).then((value) => {
      if (controller.signal.aborted) return;
      display(value);
      setPhase("ready");
    }).catch(() => {
      if (!controller.signal.aborted) setPhase("error");
    });
    return () => controller.abort();
  }, [client, attempt]);

  if (!settings) return phase === "error" ? (
    <div className="flex items-center gap-2">
      <FieldError>{t("Cannot load sandbox preferences.")}</FieldError>
      <Button variant="outline" onClick={() => {
        setPhase("loading");
        setAttempt((n) => n + 1);
      }}>{t("Retry")}</Button>
    </div>
  ) : <FieldDescription>{t("Loading…")}</FieldDescription>;

  const fields = [
    { key: "execute_seconds", min: 1, max: settings.max_execute_seconds, label: "Command timeout (seconds)" },
    { key: "idle_seconds", min: settings.max_execute_seconds + 11, max: settings.max_idle_seconds, label: "Sleep after inactivity (seconds)" },
  ] as const;
  const saving = phase === "saving";
  const inputs = fields.flatMap(({ key, label, min, max }) => {
    if (max === null) return [];
    const value = draft[key];
    const invalid = !/^\d+$/.test(value) || Number(value) < min || Number(value) > max;
    return [{ key, label, min, max, value, invalid, changed: Number(value) !== settings[key] }];
  });
  const canSave = !saving && inputs.some((input) => input.changed) && inputs.every((input) => !input.invalid);
  const preferences = {
    execute_seconds: Number(draft.execute_seconds),
    idle_seconds: settings.provider === "cube" ? Number(draft.idle_seconds) : null,
  };

  async function apply(reset: boolean) {
    if (saving || (!reset && !canSave)) return;
    setPhase("saving");
    try {
      display(reset ? await client.reset() : await client.save(preferences));
      setPhase("saved");
    } catch {
      setPhase("error");
    }
  }

  return (
    <form className="space-y-3" aria-label={t("Personal limits")} onSubmit={(event) => {
      event.preventDefault();
      void apply(false);
    }}>
      <h3 className="text-sm font-semibold">{t("Personal limits")}</h3>
      <FieldDescription>{t("Applies to your next command. Commands already running keep their limits.")}</FieldDescription>
      <SettingsFields>
        {inputs.map(({ key, label, value, min, max, invalid }) => {
          const id = "sandbox-" + key;
          return (
            <SettingsRow key={id} id={id} label={t(label)}
              description={t("Allowed range: {{min}}–{{max}} seconds.", { min, max })}
              error={invalid ? t("Enter a whole number from {{min}} to {{max}}.", { min, max }) : undefined}>
              <Input id={id} type="number" className="w-24 shrink-0 tabular-nums" min={min} max={max} step={1}
                aria-describedby={id + (invalid ? "-error" : "-help")} aria-invalid={invalid} disabled={saving}
                value={value} onChange={(event) => {
                  setDraft({ ...draft, [key]: event.target.value });
                  setPhase("ready");
                }} />
            </SettingsRow>
          );
        })}
      </SettingsFields>
      {phase === "error" && <FieldError>{t("Cannot save sandbox preferences. Check your limits and try again.")}</FieldError>}
      <div className="flex flex-wrap items-center justify-end gap-2">
        {phase === "saved" && <span role="status" className="text-xs text-muted-foreground">{t("Saved")}</span>}
        {settings.overridden && (
          <Button type="button" variant="outline" disabled={saving} onClick={() => void apply(true)}>
            {t("Restore deployment defaults")}
          </Button>
        )}
        <Button type="submit" disabled={!canSave}>{t(saving ? "Saving..." : "Save changes")}</Button>
      </div>
    </form>
  );
}
