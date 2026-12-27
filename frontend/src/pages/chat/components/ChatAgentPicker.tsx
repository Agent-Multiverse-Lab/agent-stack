import { useState } from "react";
import { Bot, ChevronDown, Search, Settings2 } from "lucide-react";

import { AgentAvatar } from "@/components/common/AgentAvatar";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { useTranslation } from "@/i18n";
import type { Agent } from "@/types/agent";

export function ChatAgentPicker({ agents, agentId, disabled, selectAgent }: {
  agents: Agent[];
  agentId?: string;
  disabled: boolean;
  selectAgent: (id: string) => void;
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const current = agents.find((agent) => agent.id === agentId);
  const keyword = query.trim().toLocaleLowerCase();
  const matches = agents.filter((agent) =>
    [agent.name, agent.id, agent.description].some((value) => value?.toLocaleLowerCase().includes(keyword)),
  );
  const label = current?.name || current?.id || t("Select agent");

  return (
    <DropdownMenu onOpenChange={(open) => { if (!open) setQuery(""); }}>
      <DropdownMenuTrigger
        render={<Button variant="ghost" size="sm" />}
        type="button"
        disabled={disabled}
        aria-label={t("Select agent")}
        aria-description={label}
        title={label}
        className="h-[30px] max-w-36 gap-1 rounded-lg px-1.5 text-[13px] text-muted-foreground"
      >
        {current ? <AgentAvatar seed={current.id} className="size-5 rounded-md" /> : <Bot />}
        <span className="truncate @max-[30rem]:sr-only">{label}</span>
        <ChevronDown aria-hidden className="size-3.5 @max-[30rem]:hidden" />
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="start" className="w-72 max-w-[calc(100vw-2rem)]">
        <div className="flex items-center gap-2 border-b px-2 py-1">
          <Search className="size-4 shrink-0 text-muted-foreground" />
          <Input
            type="search"
            aria-label={t("Search agents")}
            placeholder={t("Search agents")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape" || event.key === "ArrowDown" || event.key === "ArrowUp") return;
              event.stopPropagation();
            }}
            className="h-8 border-0 bg-transparent px-0 shadow-none focus-visible:ring-0"
          />
        </div>
        <DropdownMenuRadioGroup value={agentId ?? ""} onValueChange={(id) => selectAgent(id)} className="max-h-64 overflow-y-auto">
          {matches.map((agent) => (
            <DropdownMenuRadioItem key={agent.id} value={agent.id} closeOnClick className="gap-2 py-2">
              <AgentAvatar seed={agent.id} className="size-6 rounded-md" />
              <span className="grid min-w-0">
                <span className="truncate">{agent.name || agent.id}</span>
                {agent.description && <span className="truncate text-xs text-muted-foreground">{agent.description}</span>}
              </span>
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        {!matches.length && <p role="status" className="py-4 text-center text-sm text-muted-foreground">{t("No matching agents")}</p>}
        <DropdownMenuSeparator />
        <DropdownMenuItem render={<a
          href={current ? `/agent?tab=agents&agent=${encodeURIComponent(current.id)}` : "/agent"}
          target="_blank"
          rel="noopener noreferrer"
        />}>
          <Settings2 />{t("Agent management")}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
