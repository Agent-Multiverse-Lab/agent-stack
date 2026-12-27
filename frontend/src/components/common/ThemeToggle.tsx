import { MonitorIcon, MoonIcon, SunIcon } from "lucide-react";
import { useTheme } from "next-themes";

import { Button } from "@/components/ui/button";
import { useTranslation } from "@/i18n";

export function ThemeToggle() {
  const { t } = useTranslation();
  const { theme, setTheme } = useTheme();
  const [Icon, label, next] = theme === "dark"
    ? [MoonIcon, t("Dark"), "system"] as const
    : theme === "system"
      ? [MonitorIcon, t("System"), "light"] as const
      : [SunIcon, t("Light"), "dark"] as const;
  const title = t("Switch theme (current: {{theme}})", { theme: label });
  return (
    <Button variant="ghost" size="icon" aria-label={title} title={title} onClick={() => setTheme(next)}>
      <Icon aria-hidden />
    </Button>
  );
}
