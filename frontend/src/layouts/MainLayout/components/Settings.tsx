import { useEffect, useState } from "react";
import { cn } from "cn";
import { CircleUserIcon, SettingsIcon, UsersIcon, XIcon } from "lucide-react";
import { useTheme } from "next-themes";

import type { UserResponse } from "@/api/auth";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useTranslation } from "@/i18n";
import { SettingsCooperation } from "./SettingsCooperation";
import { SettingsFields, SettingsRow } from "./SettingsFields";
import { SettingsUsers } from "./SettingsUsers";

const sections = [
  { id: "general", name: "General", icon: SettingsIcon },
  { id: "account", name: "Account", icon: CircleUserIcon },
  { id: "users", name: "User management", icon: UsersIcon },
] as const;
type Section = (typeof sections)[number]["id"];

type SettingsProps = {
  open: boolean;
  close: () => void;
  user: UserResponse | null;
};

export function Settings({ open, close, user }: SettingsProps) {
  const { t } = useTranslation();
  const [selected, setSection] = useState<Section>("general");
  const canManageUsers = user?.is_admin && user.is_active;
  const visibleSections = sections.filter(({ id }) => id !== "users" || canManageUsers);
  const active = visibleSections.find(({ id }) => id === selected) ?? sections[0];
  const section = active.id;

  useEffect(() => {
    if (open) setSection("general");
  }, [open]);

  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) close();
      }}
    >
      <DialogContent
        showCloseButton={false}
        overlayClassName="z-[100]"
        className="top-[5dvh] z-[101] flex h-[min(84dvh,840px)] w-[90vw] max-w-[980px] translate-y-0 gap-0 overflow-hidden bg-background p-0 text-foreground max-[901px]:flex-col"
      >
        <DialogTitle className="sr-only">{t("Settings")}</DialogTitle>
        <DialogDescription className="sr-only">
          {t("Application settings.")}
        </DialogDescription>
        <DialogClose
          aria-label={t("Close")}
          render={
            <Button
              variant="ghost"
              size="icon"
              className="absolute top-2.5 left-3.5 z-10 bg-secondary text-sidebar-foreground hover:bg-sidebar-primary"
            />
          }
        >
          <XIcon aria-hidden="true" />
        </DialogClose>

        <nav
          aria-label={t("Settings sections")}
          className={cn(
            canManageUsers ? "w-52" : "w-44",
            "shrink-0 overflow-y-auto border-r border-sidebar-border bg-sidebar px-2.5 pt-13 pb-3 text-sidebar-foreground",
            "max-[901px]:w-full max-[901px]:overflow-x-auto max-[901px]:border-r-0 max-[901px]:border-b",
            "max-[901px]:bg-background max-[901px]:py-0 max-[901px]:pl-13",
          )}
        >
          <ul className="flex flex-col gap-2 max-[901px]:flex-row max-[901px]:gap-0">
            {visibleSections.map(({ id, name, icon: Icon }) => (
              <li key={id}>
                <Button
                  type="button"
                  variant="ghost"
                  data-active={section === id ? "" : undefined}
                  aria-current={section === id ? "page" : undefined}
                  onClick={() => setSection(id)}
                  className={cn(
                    "h-9 w-full justify-start gap-2.5 px-3 text-base text-sidebar-foreground",
                    "hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-2 focus-visible:ring-sidebar-ring/50",
                    "data-active:bg-sidebar-primary data-active:text-sidebar-primary-foreground",
                    "data-active:hover:bg-sidebar-primary data-active:hover:text-sidebar-primary-foreground",
                    "max-[901px]:h-13 max-[901px]:rounded-none max-[901px]:border-b-2 max-[901px]:text-sm max-[901px]:font-medium",
                    "max-[901px]:focus-visible:ring-inset max-[901px]:data-active:border-b-primary",
                    "max-[901px]:data-active:bg-transparent max-[901px]:data-active:hover:bg-transparent",
                  )}
                >
                  <Icon aria-hidden="true" className="size-4.5 max-[901px]:hidden" />
                  {t(name)}
                </Button>
              </li>
            ))}
          </ul>
        </nav>

        <section
          key={section}
          aria-labelledby="settings-section-title"
          className="@container min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-contain px-4 pt-[50px] pb-4 max-[901px]:p-5"
        >
          <h2 id="settings-section-title" className="mb-3 text-[16px] leading-snug font-semibold">
            {t(active.name)}
          </h2>
          {section === "general" ? (
            <>
              <Preferences />
              {open && user?.is_admin && <SettingsCooperation key={user.uid} />}
            </>
          ) : section === "users" ? (
            open && user && <SettingsUsers key={user.uid} currentUserId={user.id} />
          ) : (
            <AccountSummary user={user} />
          )}
        </section>
      </DialogContent>
    </Dialog>
  );
}

function Preferences() {
  const { t, i18n } = useTranslation();
  const { theme = "light", setTheme } = useTheme();
  const language = i18n.resolvedLanguage === "zh-CN" ? "zh-CN" : "en";

  return (
    <SettingsFields>
      <SettingsRow
        id="settings-theme"
        label={t("Theme")}
        description={t("Match your device or choose light or dark mode.")}
      >
        <Select value={theme} onValueChange={(value) => setTheme(value ?? "light")}>
          <SelectTrigger
            id="settings-theme"
            aria-label={t("Theme")}
            aria-describedby="settings-theme-help"
            className="w-full max-w-[260px]"
          >
            <SelectValue>
              {t(theme === "dark" ? "Dark" : theme === "system" ? "System" : "Light")}
            </SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="light">{t("Light")}</SelectItem>
            <SelectItem value="system">{t("System")}</SelectItem>
            <SelectItem value="dark">{t("Dark")}</SelectItem>
          </SelectContent>
        </Select>
      </SettingsRow>
      <SettingsRow
        id="settings-language"
        label={t("Language")}
        description={t("Choose the language for the interface.")}
      >
        <Select
          value={language}
          onValueChange={(value) => {
            if (value) void i18n.changeLanguage(value);
          }}
        >
          <SelectTrigger
            id="settings-language"
            aria-label={t("Language")}
            aria-describedby="settings-language-help"
            className="w-full max-w-[260px]"
          >
            <SelectValue>{language === "zh-CN" ? "简体中文" : "English"}</SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="en">English</SelectItem>
            <SelectItem value="zh-CN">简体中文</SelectItem>
          </SelectContent>
        </Select>
      </SettingsRow>
    </SettingsFields>
  );
}

function AccountSummary({ user }: { user: UserResponse | null }) {
  const { t } = useTranslation();

  return (
    <>
      <p className="-mt-1.5 mb-4 text-xs text-muted-foreground">{t("Your account details.")}</p>
      <div className="flex items-center gap-4 rounded-lg border border-border bg-muted p-4 @max-[521px]:flex-col @max-[521px]:items-start">
        <Avatar aria-hidden="true" className="size-20 border-[3px] border-card">
          <AvatarFallback className="bg-selection text-2xl font-semibold text-selection-foreground">
            {user?.email.charAt(0).toUpperCase() || <CircleUserIcon className="size-8" />}
          </AvatarFallback>
        </Avatar>
        <dl className={cn(
          "grid min-w-0 flex-1 grid-cols-[auto_minmax(0,1fr)] items-center gap-x-3 gap-y-1 text-sm font-medium wrap-anywhere",
          "@max-[521px]:w-full [&>dt]:text-[13px] [&>dt]:font-normal [&>dt]:text-muted-foreground",
        )}>
          <dt>{t("Email")}</dt>
          <dd>{user?.email ?? "—"}</dd>
          {user && (
            <>
              <dt>{t("User ID")}</dt>
              <dd className="font-mono text-[13px] font-normal select-text">{user.uid}</dd>
              <dt>{t("Role")}</dt>
              <dd>{t(user.is_admin ? "Administrator" : "Member")}</dd>
            </>
          )}
          <dt>{t("Status")}</dt>
          <dd className="flex items-center gap-1.5">
            <span
              aria-hidden="true"
              className={user?.is_active ? "size-2 rounded-full bg-success" : "size-2 rounded-full bg-muted-foreground"}
            />
            {user ? t(user.is_active ? "Active" : "Inactive") : t("Not logged in")}
          </dd>
        </dl>
      </div>
    </>
  );
}
