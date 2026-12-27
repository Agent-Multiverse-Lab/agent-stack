import { useState, type SubmitEvent } from "react";
import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/context/AuthContext";
import { useTranslation } from "@/i18n";

const fields = [
  ["current", "Current password"],
  ["next", "New password"],
  ["confirm", "Confirm new password"],
] as const;

export function AccountPassword({ email }: { email: string }) {
  const { t } = useTranslation();
  const { updatePassword } = useAuth();
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const current = String(data.get("current"));
    const next = String(data.get("next"));
    if ([current, next].some((value) => Array.from(value).length < 6 || Array.from(value).length > 128) || !next.trim()) {
      setError("Use 6–128 characters. The password cannot be blank.");
      return;
    }
    if (current === next) {
      setError("Choose a different password.");
      return;
    }
    if (next !== data.get("confirm")) {
      setError("Passwords do not match");
      return;
    }

    setSaving(true);
    setError("");
    try {
      const changed = await updatePassword({ current_password: current, new_password: next });
      if (changed) toast.success(t("Password changed. Sign in again with your new password."));
      else setError("Your session changed. Reload before trying again.");
    } catch (reason) {
      const status = reason instanceof ApiError ? reason.status : 0;
      if (status === 400) setError("Incorrect current password.");
      else if (status === 409 || status === 401) setError("Your session changed. Reload before trying again.");
      else setError("Unable to change password. Try again.");
    } finally {
      form.reset();
      setSaving(false);
    }
  }

  return (
    <section aria-labelledby="account-security" className="mt-6 grid gap-3">
      <h3 className="text-[16px] leading-snug font-semibold" id="account-security">{t("Security")}</h3>
      <div className="rounded-lg border border-border bg-card px-4 py-3.5 text-card-foreground">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="grid gap-1">
            <p className="text-[13px] font-medium">{t("Password")}</p>
            <FieldDescription>{t("Changing your password signs you out on all devices and invalidates your personal API keys.")}</FieldDescription>
          </div>
          {!editing && (
            <Button variant="outline" onClick={() => setEditing(true)}>{t("Change password")}</Button>
          )}
        </div>
        {editing && (
          <form
            className="mt-4 grid gap-3"
            aria-label={t("Change password")}
            noValidate
            onSubmit={submit}
            onChange={() => setError("")}
          >
            <Input type="hidden" name="username" value={email} autoComplete="username" />
            {fields.map(([name, label]) => (
              <Field key={name} className="gap-1.5 @min-[522px]:grid @min-[522px]:grid-cols-[1fr_260px] @min-[522px]:items-center">
                <FieldLabel htmlFor={"account-" + name}>{t(label)}</FieldLabel>
                <Input
                  id={"account-" + name}
                  type="password"
                  name={name}
                  autoFocus={name === "current"}
                  autoComplete={name === "current" ? "current-password" : "new-password"}
                  placeholder={name === "next" ? t("6–128 characters") : undefined}
                  required
                  disabled={saving}
                />
              </Field>
            ))}
            {error && <FieldError>{t(error)}</FieldError>}
            <div className="flex flex-wrap justify-end gap-2">
              <Button type="button" variant="ghost" disabled={saving} onClick={() => {
                setEditing(false);
                setError("");
              }}>
                {t("Cancel")}
              </Button>
              <Button type="submit" disabled={saving}>{t(saving ? "Saving..." : "Save password")}</Button>
            </div>
          </form>
        )}
      </div>
    </section>
  );
}
