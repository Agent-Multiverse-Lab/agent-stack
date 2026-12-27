import { useEffect, useState } from "react";
import { cn } from "cn";
import { BoxIcon, Building2Icon, CircleUserIcon, GlobeIcon, KeyRoundIcon, MessageSquareTextIcon, SettingsIcon, UsersIcon, VariableIcon, XIcon } from "lucide-react";
import { useTheme } from "next-themes";
import { Bug, Maximize2, Minimize2 } from "lucide-react";
import { SettingsDiagnostics } from "./SettingsDiagnostics";

import type { UserResponse } from "@/api/auth";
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
import { AgentEnvSettingsCard } from "./AgentEnvSettingsCard";
import { SettingsAccount } from "./SettingsAccount";
import { SettingsApiKeys } from "./SettingsApiKeys";
import { SettingsCooperation } from "./SettingsCooperation";
import { SettingsDepartments } from "./SettingsDepartments";
import { SettingsFeedback } from "./SettingsFeedback";
import { SettingsFields, SettingsRow } from "./SettingsFields";
import { SettingsUsers } from "./SettingsUsers";
import { UserSandboxSettingsCard } from "./UserSandboxSettingsCard";
import { WebSearchSettingsSection } from "./WebSearchSettingsSection";

const sections = [
  { id: "general", name: "General", icon: SettingsIcon },
  { id: "account", name: "Account", icon: CircleUserIcon },
  { id: "api-keys", name: "API keys", icon: KeyRoundIcon },
  { id: "environment", name: "Environment variables", icon: VariableIcon },
  { id: "sandbox", name: "Sandbox", icon: BoxIcon },
  { id: "users", name: "User management", icon: UsersIcon },
  { id: "departments", name: "Department management", icon: Building2Icon },
  { id: "feedback", name: "Answer feedback", icon: MessageSquareTextIcon },
  { id: "diagnostics", name: "Diagnostics", icon: Bug },
  { id: "web-search", name: "Web search", icon: GlobeIcon },
] as const;
type Section = (typeof sections)[number]["id"];

type SettingsProps = {
  initialSection?: Section;
  open: boolean;
  close: () => void;
  user: UserResponse | null;
};

export function Settings({ open, close, user, initialSection = "general" }: SettingsProps) {
  const { t } = useTranslation();
  const [selectedSection, setSection] = useState<Section | null>(null);
  const [full, setFull] = useState(false);
  const selected = selectedSection ?? initialSection;
  const canManageUsers = user?.is_admin && user.is_active;
  const visibleSections = sections.filter(({ id }) => {
    if (id === "general" || id === "account") return true;
    if (id === "api-keys" || id === "environment" || id === "sandbox") return user?.is_active;
    return canManageUsers;
  });
  const section = visibleSections.find(({ id }) => id === selected) ?? sections[0];

  useEffect(() => {
    if (!open) {
      setSection(null);
      setFull(false);
    }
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
        className={cn(
          "top-[5dvh] z-[101] flex h-[min(84dvh,840px)] w-[90vw] max-w-[980px] translate-y-0 gap-0 overflow-hidden bg-background p-0 text-foreground max-[901px]:flex-col",
          full && section.id === "diagnostics" && "top-0 h-dvh w-screen max-w-none rounded-none",
        )}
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
            canManageUsers ? "w-64" : user?.is_active ? "w-60" : "w-44",
            "shrink-0 overflow-y-auto border-r border-sidebar-border bg-sidebar px-2.5 pt-13 pb-3 text-sidebar-foreground",
            "max-[901px]:ml-13 max-[901px]:w-[calc(100%-3.25rem)] max-[901px]:overflow-x-auto max-[901px]:border-r-0 max-[901px]:border-b",
            "max-[901px]:bg-background max-[901px]:py-0 max-[901px]:pl-0",
          )}
        >
          <ul className="flex flex-col gap-2 max-[901px]:flex-row max-[901px]:gap-0">
            {visibleSections.map(({ id, name, icon: Icon }) => (
              <li key={id}>
                <Button
                  type="button"
                  variant="ghost"
                  data-active={section.id === id ? "" : undefined}
                  aria-current={section.id === id ? "page" : undefined}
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
          key={section.id}
          aria-labelledby="settings-section-title"
          className="@container min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-contain px-4 pt-[50px] pb-4 max-[901px]:p-5"
        >
          <h2 id="settings-section-title" className="mb-3 text-[16px] leading-snug font-semibold">
            {t(section.name)}
            {section.id === "diagnostics" && (
              <Button variant="ghost" size="icon-sm" className="float-right" aria-label={t(full ? "Restore size" : "Expand diagnostics")}
                onClick={() => setFull(!full)}>{full ? <Minimize2 /> : <Maximize2 />}</Button>
            )}
          </h2>
          {section.id === "general" && (
            <>
              <Preferences />
              {open && user?.is_admin && <SettingsCooperation key={user.uid} />}
            </>
          )}
          {open && section.id === "account" && <SettingsAccount key={user?.uid} user={user} />}
          {open && section.id === "api-keys" && user?.is_active && <SettingsApiKeys key={user.uid} />}
          {open && section.id === "environment" && user?.is_active && <AgentEnvSettingsCard key={user.uid} />}
          {open && section.id === "sandbox" && user?.is_active && <UserSandboxSettingsCard key={user.uid} />}
          {open && section.id === "users" && user && <SettingsUsers key={user.uid} currentUserId={user.id} />}
          {open && section.id === "diagnostics" && user?.is_active && user.is_admin && <SettingsDiagnostics key={user.uid} user={user} />}
          {open && section.id === "departments" && user?.is_admin && <SettingsDepartments key={user.uid} />}
          {open && section.id === "feedback" && user?.is_admin && <SettingsFeedback key={user.uid} />}
          {open && section.id === "web-search" && user?.is_admin && <WebSearchSettingsSection key={user.uid} />}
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
