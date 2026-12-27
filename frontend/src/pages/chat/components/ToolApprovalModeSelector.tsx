import { ShieldAlert, ShieldCheck } from "lucide-react";
import type { ToolApprovalMode } from "@/api/agent-run";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useTranslation } from "@/i18n";

interface ToolApprovalModeSelectorProps {
  mode: ToolApprovalMode;
  select: (value: ToolApprovalMode) => void;
  placement: "top" | "bottom";
  disabled: boolean;
}

export function ToolApprovalModeSelector({ mode, select, placement, disabled }: ToolApprovalModeSelectorProps) {
  const { t } = useTranslation();
  const trusted = mode === "always_trust";
  const title = trusted ? t("Always trust") : t("Ask before running");
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={<Button variant="ghost" size="icon" />}
        type="button"
        aria-label={t("Tool approval mode")}
        title={title}
        disabled={disabled}
        className={trusted ? "bg-destructive-muted text-destructive" : "text-muted-foreground"}
      >
        {trusted ? <ShieldAlert /> : <ShieldCheck />}
        <span className="sr-only">{title}</span>
      </DropdownMenuTrigger>
      <DropdownMenuContent side={placement} align="start" className="w-72 max-w-[90vw]">
        <DropdownMenuRadioGroup value={mode} onValueChange={(value) => {
          if (value === "default" || value === "always_trust") select(value);
        }}>
          <DropdownMenuRadioItem value="default" className="items-start">
            <ShieldCheck className="mt-0.5" />
            <span className="grid gap-1">
              <span>{t("Ask before running")}</span>
              <span className="text-xs text-muted-foreground">
                {t("Review commands, image requests and writes outside this project. Without a project, review every write.")}
              </span>
            </span>
          </DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="always_trust" className="items-start">
            <ShieldAlert className="mt-0.5 text-destructive" />
            <span className="grid gap-1">
              <span>{t("Always trust")}</span>
              <span className="text-xs text-muted-foreground">
                {t("Skip checks for new turns in this open chat and their child tasks, including paid image requests that send prompts and source images to a provider.")}
              </span>
            </span>
          </DropdownMenuRadioItem>
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
