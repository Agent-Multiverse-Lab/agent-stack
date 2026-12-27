import { useState } from "react";
import { ArrowUpIcon, BoxIcon, LibraryBigIcon } from "lucide-react";
import { Link, useNavigate } from "react-router";

import { ModelSelector } from "@/components/common/ModelSelector";
import { ThemeToggle } from "@/components/common/ThemeToggle";

import logoUrl from "@/assets/logo.svg";
import { Button, buttonVariants } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useChatEntry } from "@/context/ChatEntry";
import { useModel } from "@/context/ModelContext";
import { useTranslation } from "@/i18n";
import { HomeAgentPreview } from "./HomeAgentPreview";
import { KnowledgeFlow } from "./KnowledgeFlow";
import { useHomeMotion } from "./useHomeMotion";

export function HomePage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const pending = useChatEntry();
  const { models, selectedModelId, loading, selectModel } = useModel();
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
        <header className="mx-auto flex w-full min-h-20 max-w-[1440px] items-center justify-between gap-2 px-5 sm:px-10 min-[900px]:min-h-[104px] min-[900px]:px-14 min-[1200px]:px-20 [@media(max-height:760px)]:min-h-[84px]">
          <div className="flex items-center gap-3 text-xl font-semibold">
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
        <main className="mx-auto flex w-full max-w-[800px] flex-1 flex-col justify-center px-5 pt-12 pb-20 text-center min-[900px]:pb-[120px] [@media(max-height:760px)]:pt-9 [@media(max-height:760px)]:pb-[52px]">
          <h1 className="mb-[38px] leading-normal text-balance [@media(max-height:760px)]:mb-[30px]">
            <span className="block text-[clamp(1.25rem,3.5vw,1.875rem)] font-normal text-muted-foreground">Agent Multiverse</span>
            <span className="relative mt-1 inline-block text-[clamp(1.55rem,6vw,3rem)] font-semibold tracking-tight after:absolute after:inset-x-[15%] after:-bottom-2 after:h-1.5 after:-rotate-2 after:rounded-[50%] after:border-t after:border-muted-foreground/50">
              A universe for agents.
            </span>
          </h1>
          <form
            className="@container rounded-[24px] border border-input bg-card p-3 text-card-foreground shadow-md transition-colors focus-within:border-primary motion-reduce:transition-none sm:px-5 sm:pt-5 sm:pb-3.5"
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
              className="max-h-48 min-h-20 resize-none border-0 bg-transparent px-0.5 pt-0.5 pb-[18px] text-[17px] leading-[26px] focus-visible:ring-0"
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
              <div className="ml-auto flex shrink-0 items-center gap-2">
                {models.length > 0 && (
                  <ModelSelector
                    models={models}
                    selectedId={selectedModelId}
                    loading={loading}
                    disabled={false}
                    placement="bottom"
                    select={selectModel}
                  />
                )}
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
            <span className="inline-block">{t("Review your draft in chat before sending.")}</span>{" "}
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
        <footer className="flex min-h-16 items-center justify-center text-[11px] text-muted-foreground">AM</footer>
      </div>
    </div>
  );
}
