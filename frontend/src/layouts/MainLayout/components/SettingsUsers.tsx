import { useEffect, useState } from "react";
import { ChevronLeftIcon, ChevronRightIcon, RefreshCwIcon, SearchIcon } from "lucide-react";

import type { UserResponse } from "@/api/auth";
import { listUsers, setUserActive, usersPageSize, type UserPage, type UserQuery } from "@/api/user-admin";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useTranslation } from "@/i18n";

const statuses = [
  { value: "all", label: "All statuses", active: undefined },
  { value: "active", label: "Active", active: true },
  { value: "inactive", label: "Inactive", active: false },
] as const;

export function SettingsUsers({ currentUserId }: { currentUserId: number }) {
  const { t } = useTranslation();
  const [query, setQuery] = useState<UserQuery>({ q: "", page: 1 });
  const [result, setResult] = useState<UserPage>();
  const [failed, setFailed] = useState(false);
  const [target, setTarget] = useState<UserResponse>();
  const status = statuses.find((item) => item.active === query.is_active) ?? statuses[0];
  const pages = Math.ceil((result?.total ?? 0) / usersPageSize);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setResult(undefined);
    setFailed(false);
    const timer = window.setTimeout(async () => {
      try {
        const data = await listUsers({ ...query, q: query.q.trim() }, signal);
        if (signal.aborted) return;
        // Changing the last matching member's status can remove the current page.
        const lastPage = Math.max(1, Math.ceil(data.total / usersPageSize));
        if (query.page > lastPage) setQuery({ ...query, page: lastPage });
        else setResult(data);
      } catch {
        if (!signal.aborted) setFailed(true);
      }
    }, query.q ? 250 : 0);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query]);

  function reload() {
    setQuery({ ...query });
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-[1_1_14rem]">
          <SearchIcon aria-hidden="true" className="absolute top-2 left-2.5 size-4 text-muted-foreground" />
          <Input
            type="search"
            className="pl-8"
            maxLength={255}
            placeholder={t("Search by email or user ID")}
            aria-label={t("Search by email or user ID")}
            value={query.q}
            onChange={(event) => setQuery({ ...query, q: event.target.value, page: 1 })}
          />
        </div>
        <Select value={status.value} onValueChange={(value) => {
          const next = statuses.find((item) => item.value === value);
          if (next) setQuery({ ...query, is_active: next.active, page: 1 });
        }}>
          <SelectTrigger aria-label={t("Status")} className="min-w-32 @max-[410px]:flex-1">
            <SelectValue>{t(status.label)}</SelectValue>
          </SelectTrigger>
          <SelectContent>
            {statuses.map((item) => (
              <SelectItem key={item.value} value={item.value}>{t(item.label)}</SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button variant="outline" size="icon" aria-label={t("Refresh")} onClick={reload} disabled={!result && !failed}>
          <RefreshCwIcon aria-hidden="true" />
        </Button>
      </div>
      {failed ? (
        <div role="alert" className="flex items-center gap-2 text-sm text-destructive">
          {t("Unable to load users.")}
          <Button variant="outline" size="sm" onClick={reload}>{t("Retry")}</Button>
        </div>
      ) : !result ? (
        <p role="status" className="text-sm text-muted-foreground">{t("Loading…")}</p>
      ) : !result.items.length ? (
        <p role="status" className="py-8 text-center text-sm text-muted-foreground">{t("No matching users")}</p>
      ) : (
        <>
          <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground tabular-nums">
            <span>{t("Users ({{total}})", { total: result.total })}</span>
            {pages > 1 && (
              <div className="flex items-center gap-2">
                <Button variant="ghost" size="icon-sm" aria-label={t("Previous page")}
                  disabled={query.page === 1} onClick={() => setQuery({ ...query, page: query.page - 1 })}>
                  <ChevronLeftIcon aria-hidden="true" />
                </Button>
                {t("Page {{page}} of {{count}}", { page: query.page, count: pages })}
                <Button variant="ghost" size="icon-sm" aria-label={t("Next page")}
                  disabled={query.page >= pages} onClick={() => setQuery({ ...query, page: query.page + 1 })}>
                  <ChevronRightIcon aria-hidden="true" />
                </Button>
              </div>
            )}
          </div>
          <ul className="divide-y border-t text-sm">
            {result.items.map((user) => (
              <li key={user.id} className="grid grid-cols-[minmax(0,1fr)_7rem_6rem_5rem] items-center gap-2 py-3 @max-[560px]:grid-cols-[minmax(0,1fr)_5rem_4.5rem]">
                <div className="min-w-0 wrap-anywhere select-text @max-[560px]:col-span-full">
                  <p className="font-medium">{user.email}</p>
                  <p className="font-mono text-xs text-muted-foreground">
                    <span className="sr-only">{t("User ID")} </span>{user.uid}
                  </p>
                </div>
                <span className="text-xs text-muted-foreground">{t(user.is_admin ? "Administrator" : "Member")}</span>
                <span className="flex items-center gap-1.5 text-xs">
                  <span aria-hidden="true" className={user.is_active ? "size-2 rounded-full bg-success" : "size-2 rounded-full bg-muted-foreground"} />
                  {t(user.is_active ? "Active" : "Inactive")}
                </span>
                <div className="justify-self-end">
                  {user.id === currentUserId || user.is_admin ? (
                    <span className="text-xs text-muted-foreground">{t(user.id === currentUserId ? "You" : "Protected")}</span>
                  ) : (
                    <Button variant="outline" size="sm"
                      aria-label={t(user.is_active ? "Disable {{email}}" : "Enable {{email}}", { email: user.email })}
                      onClick={() => setTarget(user)}>
                      {t(user.is_active ? "Disable" : "Enable")}
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
      {target && <ConfirmStatus user={target} onClose={() => setTarget(undefined)} onSaved={reload} />}
    </div>
  );
}

function ConfirmStatus({ user, onClose, onSaved }: {
  user: UserResponse;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { t } = useTranslation();
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);

  async function save() {
    if (saving) return;
    setSaving(true);
    setFailed(false);
    try {
      await setUserActive(user.id, !user.is_active);
      onClose();
      onSaved();
    } catch {
      setSaving(false);
      setFailed(true);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !saving) onClose(); }}>
      <DialogContent showCloseButton={false} forceRenderOverlay overlayClassName="z-[110]" className="z-[111] w-[90vw] max-w-md">
        <DialogTitle className="text-base wrap-anywhere">
          {t(user.is_active ? "Disable {{email}}?" : "Enable {{email}}?", { email: user.email })}
        </DialogTitle>
        <DialogDescription>
          {t(user.is_active
            ? "This member will lose access until you enable their account again. Their data will be kept."
            : "This member can sign in again. Unexpired sessions may regain access.")}
        </DialogDescription>
        {failed && <p role="alert" className="text-sm text-destructive">{t("Unable to update this account. Refresh the list and try again.")}</p>}
        <DialogFooter>
          <Button variant="outline" disabled={saving} onClick={onClose}>{t("Cancel")}</Button>
          <Button variant={user.is_active ? "destructive" : "default"} disabled={saving} onClick={save}>
            {saving ? t("Saving...") : t(user.is_active ? "Disable" : "Enable")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
