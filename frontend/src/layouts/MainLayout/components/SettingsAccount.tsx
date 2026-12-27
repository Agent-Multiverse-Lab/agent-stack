import { useState } from "react";
import { CircleUserIcon, Copy, Pencil, RefreshCw } from "lucide-react";
import { toast } from "sonner";

import type { UserResponse } from "@/api/auth";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import { FieldDescription, FieldError } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/context/AuthContext";
import { useAccountName } from "@/context/useAccountName";
import { useTranslation } from "@/i18n";
import { AccountActivity } from "./AccountActivity";
import { AccountMemory } from "./AccountMemory";
import { AccountPassword } from "./AccountPassword";

export function SettingsAccount({ user }: { user: UserResponse | null }) {
  const { t, i18n } = useTranslation();
  const { accessToken, restore } = useAuth();
  const { name, save } = useAccountName(user);
  const [draft, setDraft] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshFailed, setRefreshFailed] = useState(false);
  const accountToken = user?.is_active && accessToken;
  const invalidName = draft !== null && (Array.from(draft.trim()).length === 1 || Array.from(draft.trim()).length > 20);

  async function refresh() {
    setRefreshing(true);
    setRevision((value) => value + 1);
    setRefreshFailed(!(await restore(true)));
    setRefreshing(false);
  }

  async function copyId(uid: string) {
    try {
      await navigator.clipboard.writeText(uid);
      toast.success(t("User ID copied"));
    } catch {
      toast.error(t("Select the user ID and copy it manually."));
    }
  }

  return (
    <>
      <div className="-mt-1.5 mb-3 flex items-center justify-between gap-2">
        <FieldDescription>{t("Your account details.")}</FieldDescription>
        {accountToken && (
          <Button size="icon-sm" variant="ghost" aria-label={t("Refresh account")} title={t("Refresh account")}
            disabled={refreshing} onClick={() => void refresh()}>
            <RefreshCw className={refreshing ? "motion-safe:animate-spin" : ""} />
          </Button>
        )}
      </div>
      {refreshFailed && <FieldError>{t("Unable to refresh account details.")}</FieldError>}
      <div className="flex items-center gap-4 rounded-lg border border-border bg-muted p-4 @max-[521px]:flex-col @max-[521px]:items-start">
        <Avatar aria-hidden="true" className="size-20 border-[3px] border-card">
          <AvatarFallback className="bg-selection text-2xl font-semibold text-selection-foreground">
            {Array.from(name)[0]?.toUpperCase() || <CircleUserIcon className="size-8" />}
          </AvatarFallback>
        </Avatar>
        <dl className="grid min-w-0 flex-1 grid-cols-[auto_minmax(0,1fr)] items-center gap-x-3 gap-y-1 text-sm font-medium wrap-anywhere @max-[521px]:w-full [&>dt]:text-[13px] [&>dt]:font-normal [&>dt]:text-muted-foreground">
          {user && (
            <>
              <dt>{t("Display name")}</dt>
              <dd>
                {draft === null ? (
                  <div className="flex items-center gap-1">
                    {name}
                    {accountToken && (
                      <Button size="icon-xs" variant="ghost" aria-label={t("Edit display name")} onClick={() => setDraft(name)}>
                        <Pencil />
                      </Button>
                    )}
                  </div>
                ) : (
                  <form className="grid gap-2 py-1" onSubmit={(event) => {
                    event.preventDefault();
                    if (invalidName) return;
                    try {
                      save(draft.trim());
                      setDraft(null);
                    } catch {
                      toast.error(t("Unable to save display name."));
                    }
                  }} onKeyDown={(event) => {
                    if (event.key === "Escape") {
                      event.stopPropagation();
                      event.preventDefault();
                      setDraft(null);
                    }
                  }}>
                    <div className="flex flex-wrap gap-1">
                      <Input className="min-w-28 flex-1" aria-label={t("Display name")} aria-describedby="name-help"
                        aria-invalid={invalidName} autoFocus value={draft} onChange={(event) => setDraft(event.target.value)} />
                      <Button type="button" variant="ghost" onClick={() => setDraft(null)}>{t("Cancel")}</Button>
                      <Button type="submit" disabled={invalidName}>{t("Save")}</Button>
                    </div>
                    <FieldDescription id="name-help">{t("Only in this browser. Enter 2–20 characters or leave blank to reset.")}</FieldDescription>
                  </form>
                )}
              </dd>
            </>
          )}
          <dt>{t("Email")}</dt>
          <dd>{user?.email ?? "—"}</dd>
          {user && (
            <>
              <dt>{t("User ID")}</dt>
              <dd className="flex items-center gap-1">
                <span className="font-mono text-[13px] font-normal select-text">{user.uid}</span>
                <Button variant="ghost" size="icon-xs" aria-label={t("Copy ID")} title={t("Copy ID")} onClick={() => void copyId(user.uid)}>
                  <Copy />
                </Button>
              </dd>
              <dt>{t("Role")}</dt>
              <dd>{t(user.is_admin ? "Administrator" : "Member")}</dd>
              {user.created_at && (
                <>
                  <dt>{t("Joined")}</dt>
                  <dd><time dateTime={user.created_at}>{new Date(user.created_at).toLocaleDateString(i18n.resolvedLanguage)}</time></dd>
                </>
              )}
            </>
          )}
          <dt>{t("Status")}</dt>
          <dd className="flex items-center gap-1.5">
            <span aria-hidden="true" className={user?.is_active ? "size-2 rounded-full bg-success" : "size-2 rounded-full bg-muted-foreground"} />
            {user ? t(user.is_active ? "Active" : "Inactive") : t("Not logged in")}
          </dd>
        </dl>
      </div>
      {user && accountToken && (
        <>
          <AccountMemory key={accountToken} accessToken={accountToken} />
          <AccountPassword email={user.email} />
          <AccountActivity revision={revision} accessToken={accountToken} />
        </>
      )}
    </>
  );
}
