import { useEffect, useState } from "react";

import {
  getCooperationSettings,
  resetCooperationSettings,
  saveCooperationSettings,
  type CooperationLimits,
  type CooperationSettings,
} from "@/api/cooperation";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Field, FieldContent, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { useTranslation } from "@/i18n";

const fields = [
  {
    key: "max_cooperation_depth",
    label: "Maximum depth",
    help: "The root is level 0. Set 0 to prevent new child sessions.",
    min: 0,
  },
  {
    key: "max_cooperation_concurrency",
    label: "Concurrent runs per tree",
    help: "Includes the root. Suspended runs release their slots.",
    min: 1,
  },
] as const;
const max = 2_147_483_647;

function valid(value: string, min: number) {
  return /^\d+$/.test(value) && Number(value) >= min && Number(value) <= max;
}

export function SettingsCooperation() {
  const { t } = useTranslation();
  const [settings, setSettings] = useState<CooperationSettings>();
  const [draft, setDraft] = useState<Record<keyof CooperationLimits, string>>({
    max_cooperation_depth: "",
    max_cooperation_concurrency: "",
  });
  const [status, setStatus] = useState<"loading" | "ready" | "saving" | "saved" | "error">("loading");
  const [attempt, setAttempt] = useState(0);

  function display(result: CooperationSettings) {
    setSettings(result);
    setDraft({
      max_cooperation_depth: String(result.max_cooperation_depth),
      max_cooperation_concurrency: String(result.max_cooperation_concurrency),
    });
  }

  useEffect(() => {
    const controller = new AbortController();
    getCooperationSettings(controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      display(result);
      setStatus("ready");
    }).catch(() => {
      if (!controller.signal.aborted) setStatus("error");
    });
    return () => controller.abort();
  }, [attempt]);

  const saving = status === "saving";
  const changed = settings && fields.some(({ key }) => Number(draft[key]) !== settings[key]);
  const canSave = changed && !saving && fields.every(({ key, min }) => valid(draft[key], min));

  async function apply(reset: boolean) {
    if (saving || (!reset && !canSave)) return;
    setStatus("saving");
    try {
      const result = reset ? await resetCooperationSettings() : await saveCooperationSettings({
        max_cooperation_depth: Number(draft.max_cooperation_depth),
        max_cooperation_concurrency: Number(draft.max_cooperation_concurrency),
      });
      display(result);
      setStatus("saved");
    } catch {
      setStatus("error");
    }
  }

  return (
    <form
      className="flex flex-col gap-3 pt-3"
      aria-label={t("Session cooperation")}
      onSubmit={(event) => {
        event.preventDefault();
        void apply(false);
      }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-medium">{t("Session cooperation")}</h3>
        {settings && (
          <Badge variant="outline" className="font-normal">
            {t(settings.overridden ? "Admin override" : "Deployment defaults")}
          </Badge>
        )}
      </div>
      {status === "loading" && <FieldDescription>{t("Loading…")}</FieldDescription>}
      {status === "error" && (
        <div className="flex items-center gap-2">
          <FieldError>{t(settings ? "Unable to save cooperation settings." : "Unable to load cooperation settings.")}</FieldError>
          {!settings && (
            <Button type="button" variant="outline" size="sm" onClick={() => {
              setStatus("loading");
              setAttempt((value) => value + 1);
            }}>
              {t("Retry")}
            </Button>
          )}
        </div>
      )}
      {settings && (
        <>
          {fields.map(({ key, label, min, help }) => {
            const invalid = !valid(draft[key], min);
            return (
              <Field key={key} orientation="horizontal" data-invalid={invalid}>
                <FieldContent>
                  <FieldLabel htmlFor={key}>{t(label)}</FieldLabel>
                  <FieldDescription id={key + "-help"}>{t(help)}</FieldDescription>
                  {invalid && <FieldError id={key + "-error"}>{t("Enter a whole number from {{min}} to {{max}}.", { min, max })}</FieldError>}
                </FieldContent>
                <Input
                  id={key}
                  type="number"
                  className="w-24 shrink-0 tabular-nums"
                  aria-describedby={key + (invalid ? "-error" : "-help")}
                  aria-invalid={invalid}
                  min={min}
                  max={max}
                  step={1}
                  disabled={saving}
                  value={draft[key]}
                  onChange={(event) => {
                    setDraft({ ...draft, [key]: event.target.value });
                    setStatus("ready");
                  }}
                />
              </Field>
            );
          })}
          <FieldDescription>{t("Applies to all users. Active runs continue.")}</FieldDescription>
          <div className="flex flex-wrap items-center justify-end gap-2">
            {status === "saved" && <span role="status" className="text-xs text-muted-foreground">{t("Saved")}</span>}
            {settings.overridden && (
              <Button type="button" variant="outline" size="sm" disabled={saving} onClick={() => void apply(true)}>
                {t("Restore deployment defaults")}
              </Button>
            )}
            <Button type="submit" size="sm" disabled={!canSave}>
              {t(saving ? "Saving..." : "Save changes")}
            </Button>
          </div>
        </>
      )}
    </form>
  );
}
