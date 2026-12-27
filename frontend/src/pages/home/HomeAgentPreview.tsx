import { useEffect, useState } from "react";
import { ChevronDownIcon } from "lucide-react";

import { listChatAgents } from "@/api/thread";
import { AgentAvatar } from "@/components/common/AgentAvatar";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useTranslation } from "@/i18n";
import type { Agent } from "@/types/agent";

export function HomeAgentPreview({
  rotate, agentId, onChange,
}: {
  rotate: boolean;
  agentId?: string;
  onChange: (id: string) => void;
}) {
  const { t } = useTranslation();
  const [agents, setAgents] = useState<Agent[]>([]);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [open, setOpen] = useState(false);
  const [chosen, setChosen] = useState(false);

  useEffect(() => {
    if (status !== "loading") return;
    let current = true;
    void listChatAgents().then((items) => {
      if (!current) return;
      setAgents(items);
      if (items.length) onChange(items[0].id);
      setStatus("ready");
    }).catch(() => {
      if (current) setStatus("error");
    });
    return () => { current = false; };
  }, [status, onChange]);

  const index = agents.findIndex((agent) => agent.id === agentId);
  const agent = agents[index];
  useEffect(() => {
    if (!rotate || open || chosen || agents.length < 2) return;
    const timer = window.setTimeout(() => onChange(agents[(index + 1) % agents.length].id), 5000);
    return () => window.clearTimeout(timer);
  }, [agents, index, rotate, open, chosen, onChange]);

  if (status === "loading") return <span role="status">{t("Loading...")}</span>;
  if (status === "error") {
    return (
      <div role="alert" className="flex min-w-0 flex-wrap items-center gap-x-1">
        {t("Could not load agents")}
        <Button variant="link" type="button" size="sm" onClick={() => setStatus("loading")}>
          {t("Retry")}
        </Button>
      </div>
    );
  }
  if (!agent) return <span role="status">{t("No agent is available for chat")}</span>;

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger
        render={<Button variant="ghost" type="button" />}
        className="min-w-0 shrink px-1.5"
        aria-label={t("Select agent")}
        aria-description={agent.name}
        title={agent.name}
      >
        <span key={agent.id} className="flex min-w-0 items-center gap-2 motion-safe:animate-in motion-safe:fade-in">
          <AgentAvatar seed={agent.id} className="size-6 rounded-md" />
          <span className="truncate">{agent.name}</span>
        </span>
        <ChevronDownIcon aria-hidden className="size-3.5 text-muted-foreground" />
      </DropdownMenuTrigger>
      <DropdownMenuContent className="w-64 max-w-[calc(100vw-2rem)]">
        <DropdownMenuRadioGroup
          value={agent.id}
          onValueChange={(id) => {
            setChosen(true);
            onChange(id);
          }}
        >
          {agents.map((item) => (
            <DropdownMenuRadioItem
              key={item.id}
              value={item.id}
              closeOnClick
              onClick={() => setChosen(true)}
              className="gap-2 py-2"
            >
              <AgentAvatar seed={item.id} className="size-6 rounded-md" />
              <span className="grid min-w-0">
                <span className="truncate">{item.name}</span>
                {item.description && <span className="truncate text-xs text-muted-foreground">{item.description}</span>}
              </span>
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
