import { useState } from "react";
import { ArrowUpIcon, BoxIcon, LibraryBigIcon, MonitorIcon, MoonIcon, SunIcon } from "lucide-react";
import { useTheme } from "next-themes";
import { Link, useNavigate } from "react-router";

import logoUrl from "@/assets/logo.svg";
import { Button, buttonVariants } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useChatEntry } from "@/context/ChatEntry";
import { useModel } from "@/context/ModelContext";
import { useTranslation } from "@/i18n";
import { HomeAgentPreview } from "./HomeAgentPreview";
import { KnowledgeFlow } from "./KnowledgeFlow";
import { useHomeMotion } from "./useHomeMotion";

function ThemeToggle() {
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

export function HomePage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const pending = useChatEntry();
  const { models, selectedModelId } = useModel();
  const selectedModel = models.find((item) => item.id === selectedModelId);
  const [prompt, setPrompt] = useState("");
  const [agentId, setAgentId] = useState<string>();
  const [focused, setFocused] = useState(false);
  const [hovered, setHovered] = useState(false);
  const engaged = focused || Boolean(prompt.trim());
  const motion = useHomeMotion();

  function continueInChat() {
    if (pending) pending.current = { text: prompt.trim(), agentId };
    void navigate("/");
  }

  return (
    <div className="h-dvh overflow-auto bg-background text-foreground">
      <div className="relative isolate flex min-h-full flex-col">
        <KnowledgeFlow motion={motion} engaged={engaged} />
        <header className="mx-auto flex w-full max-w-[1440px] items-center justify-between gap-2 px-5 py-5 sm:px-12 sm:py-8 lg:px-20">
          <div className="flex items-center gap-2 text-xl font-semibold">
            <img src={logoUrl} alt="" className="size-8" />
            AM
          </div>
          <nav aria-label={t("Home navigation")} className="flex items-center gap-2 sm:gap-4">
            <ThemeToggle />
            {prompt.trim() ? (
              <Button onClick={continueInChat}>{t("Chat")}</Button>
            ) : (
              <Link to="/" className={buttonVariants()}>{t("Chat")}</Link>
            )}
          </nav>
        </header>
        <main className="mx-auto flex w-full max-w-[800px] flex-1 flex-col justify-center px-5 pt-10 pb-24 text-center">
          <h1 className="mb-9 text-[clamp(1.75rem,4.5vw,3rem)] leading-tight font-semibold tracking-tight text-balance">
            A universe for agents.
          </h1>
          <form
            className="rounded-3xl border border-input bg-card p-3 text-card-foreground shadow-sm transition-colors focus-within:border-primary motion-reduce:transition-none sm:p-4"
            onSubmit={(event) => { event.preventDefault(); continueInChat(); }}
            onFocus={() => setFocused(true)}
            onBlur={() => setFocused(false)}
            onMouseEnter={() => setHovered(true)}
            onMouseLeave={() => setHovered(false)}
          >
            <Textarea
              aria-label={t("Question or task")}
              aria-describedby="home-guidance"
              placeholder={t("Ask anything")}
              className="max-h-48 min-h-20 resize-none border-0 bg-transparent px-1.5 text-base focus-visible:ring-0"
              rows={2}
              value={prompt}
              onChange={(event) => setPrompt(event.target.value)}
              onKeyDown={(event) => {
                if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing || event.keyCode === 229) return;
                event.preventDefault();
                continueInChat();
              }}
            />
            <div className="flex min-h-9 items-center gap-3 text-left text-sm text-muted-foreground">
              <HomeAgentPreview rotate={motion && !engaged && !hovered} agentId={agentId} onChange={setAgentId} />
              <div className="ml-auto flex shrink-0 items-center gap-4">
                {selectedModel && <span className="hidden max-w-48 truncate sm:block" title={selectedModel.name}>{selectedModel.name}</span>}
                <Button
                  type="submit"
                  size="icon"
                  className="size-9 rounded-full"
                  aria-label={t("Continue in chat")}
                  title={t("Continue in chat")}
                >
                  <ArrowUpIcon aria-hidden className="size-5" />
                </Button>
              </div>
            </div>
          </form>
          <p id="home-guidance" className="mt-3 text-xs text-balance text-muted-foreground">
            {t("Review your draft in chat before sending.")}{" "}
            <span className="inline-block">{t("Use @ in chat to reference a knowledge base.")}</span>
          </p>
          <nav aria-label={t("Workspaces")} className="mt-5 flex justify-center gap-2">
            <Link to="/agent" className={buttonVariants({ variant: "ghost" })}>
              <BoxIcon aria-hidden />{t("Agent")}
            </Link>
            <Link to="/knowledge" className={buttonVariants({ variant: "ghost" })}>
              <LibraryBigIcon aria-hidden />{t("Knowledge")}
            </Link>
          </nav>
        </main>
        <footer className="pb-6 text-center text-xs text-muted-foreground">Agent Multiverse</footer>
      </div>
    </div>
  );
}
