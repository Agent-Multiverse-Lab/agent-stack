import { useRef, useState } from "react";
import { ChevronRight, MessageCircleQuestion, Network } from "lucide-react";

import type { SessionMember } from "@/api/cooperation";
import { resumeTurn } from "@/api/turn";
import { Button } from "@/components/ui/button";
import { useTranslation } from "@/i18n";
import { hasActiveTurn, type Cooperation } from "../hooks/useCooperation";
import { AskUser } from "./AskUser";

export function MemberQuestion({ root, member, refresh }: {
  root: string;
  member: SessionMember;
  refresh: () => void;
}) {
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const last = useRef<{ key: string; id: string } | null>(null);
  const { t } = useTranslation();
  const question = member.pending_interaction;

  async function answer(answers: Record<string, string>) {
    if (!member.turn_id || !member.run_id || !question || sending) return;
    setSending(true);
    setError("");
    const key = JSON.stringify([member.run_id, question.waitpoint_id, answers]);
    if (last.current?.key !== key) last.current = { key, id: crypto.randomUUID() };
    try {
      await resumeTurn({ threadId: member.thread_id, turnId: member.turn_id }, {
        root_thread_id: root,
        expected_run_id: member.run_id,
        waitpoint_id: question.waitpoint_id,
        request_id: last.current.id,
        answers,
      });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Request failed"));
      setSending(false);
    } finally {
      refresh();
    }
  }

  if (!question) return null;
  return (
    <section className="grid min-w-0 gap-1.5" aria-label={t("Agent questions")}>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <AskUser interaction={question} disabled={sending} submit={(answers) => void answer(answers)} />
    </section>
  );
}

export function ChildQuestions({ tree, showQuestion, onOpen }: {
  tree: Cooperation;
  showQuestion: boolean;
  onOpen: (id?: string) => void;
}) {
  const { t } = useTranslation();
  const { children, questions, root, error, visible, stopped, refresh } = tree;
  if (!children.length && !error && !stopped) return null;
  const busy = children.filter(hasActiveTurn).length;
  const first = questions[0];

  return (
    <div className="grid min-w-0 gap-1.5">
      <div className="flex min-w-0 items-center gap-1 overflow-x-auto">
        {(children.length > 0 || stopped) && (
          <Button size="sm" variant="ghost" className="shrink-0 gap-1.5 text-xs max-lg:fixed max-lg:top-2 max-lg:right-2 max-lg:z-20 max-lg:h-8 max-lg:border max-lg:bg-card" aria-expanded={visible}
            onClick={() => onOpen()}>
            <Network className="size-4 text-primary" />
            {t("Collaboration")} · {children.length}
            {stopped ? <span>{t("Stopped")}</span> : busy > 0 &&
              <span className="text-muted-foreground">{t("{{count}} in progress", { count: busy })}</span>}
            <ChevronRight className="size-3.5" />
          </Button>
        )}
        {questions.map((member) => (
          <Button key={member.thread_id} size="sm" variant="outline" title={member.path}
            className="max-w-48 shrink-0 text-xs text-primary" onClick={() => onOpen(member.thread_id)}>
            <MessageCircleQuestion className="size-3.5" />
            <span className="truncate">{member.path}</span>
          </Button>
        ))}
      </div>
      {error && !visible && (
        <div role="alert" className="text-xs text-destructive">{t(error)}
          <Button size="sm" variant="link" onClick={refresh}>{t("Retry")}</Button>
        </div>
      )}
      {showQuestion && !visible && !stopped && first && (
        <MemberQuestion key={first.pending_interaction?.waitpoint_id} member={first} root={root} refresh={refresh} />
      )}
    </div>
  );
}
