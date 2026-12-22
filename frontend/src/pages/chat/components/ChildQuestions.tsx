import { useEffect, useRef, useState } from "react";

import { getCooperationTree, type SessionMember } from "@/api/cooperation";
import { resumeTurn } from "@/api/turn";
import { useTranslation } from "@/i18n";
import { AskUser } from "./AskUser";

interface Props {
  root: string;
  active: boolean;
}

// 子会话有自己的等待点和执行流。父会话只展示问题，不接管子会话的流。
export function ChildQuestions({ root, active }: Props) {
  const [children, setChildren] = useState<SessionMember[]>([]);
  const [revision, refresh] = useState(0);
  const [loadError, setLoadError] = useState("");
  const [answerError, setAnswerError] = useState<{ runId: string; message: string } | null>(null);
  const [sending, setSending] = useState(false);
  const last = useRef<{ key: string; id: string } | null>(null);
  const { t } = useTranslation();

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let failures = 0;
    async function load() {
      try {
        const { members } = await getCooperationTree(root, controller.signal);
        if (controller.signal.aborted) return;
        const open = members.filter((item) => item.thread_id !== root &&
          ["running", "waiting", "cancel_requested"].includes(item.status));
        setLoadError("");
        setChildren(open);
        failures = 0;
        if (!active && !open.length) return;
      } catch (cause) {
        if (controller.signal.aborted) return;
        failures++;
        if (failures >= 3 && cause instanceof Error) setLoadError(cause.message);
      }
      timer = setTimeout(load, Math.min(30000, 4000 * 2 ** failures));
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [root, active, revision]);

  const child = children.find((item) => item.pending_interaction && item.turn_id && item.run_id);
  const question = child?.pending_interaction;
  async function answer(answers: Record<string, string>) {
    if (!child?.turn_id || !child.run_id || !question || sending) return;
    setSending(true);
    setAnswerError(null);
    const key = JSON.stringify([child.run_id, question.waitpoint_id, answers]);
    if (last.current?.key !== key) last.current = { key, id: crypto.randomUUID() };
    try {
      await resumeTurn({ threadId: child.thread_id, turnId: child.turn_id }, {
        root_thread_id: root,
        expected_run_id: child.run_id,
        waitpoint_id: question.waitpoint_id,
        request_id: last.current.id,
        answers,
      });
      setChildren((items) => items.filter((item) => item.run_id !== child.run_id));
    } catch (cause) {
      setAnswerError({ runId: child.run_id, message: cause instanceof Error ? cause.message : String(cause) });
    } finally {
      refresh((value) => value + 1);
      setSending(false);
    }
  }

  const error = answerError && answerError.runId === child?.run_id ? answerError.message : loadError;
  if (!question && !error) return null;
  return (
    <section className="grid gap-1.5" aria-label={t("Agent questions")}>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {question && child && (
        <>
          <p className="truncate px-3 text-sm text-muted-foreground" title={child.path}>
            {child.path}
          </p>
          <AskUser key={question.created_by_run_id} interaction={question} disabled={sending}
            submit={(answers) => void answer(answers)} />
        </>
      )}
    </section>
  );
}
