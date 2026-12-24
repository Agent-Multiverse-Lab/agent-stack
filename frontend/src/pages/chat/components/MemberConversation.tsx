import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowUp, Square } from "lucide-react";

import { createAgentRun } from "@/api/agent-run";
import type { SessionMember } from "@/api/cooperation";
import { getThreadDetail, type ThreadDetailResponse } from "@/api/thread";
import { cancelTurn } from "@/api/turn";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useTranslation } from "@/i18n";
import { hasActiveTurn, memberStatus, type Cooperation } from "../hooks/useCooperation";
import { toChatMessages } from "../hooks/useThread";
import { AgentSessionMessages } from "./AgentSessionMessages";
import { MemberQuestion } from "./ChildQuestions";

interface Props {
  tree: Cooperation;
  member: SessionMember;
  active: boolean;
}

// 仅观察选中成员的持久历史。切换标签时保留各自草稿和滚动位置，主会话的流始终不变。
export function MemberConversation({ tree, member, active }: Props) {
  const { t } = useTranslation();
  const { thread_id: id, run_id: runId, turn_id: turnId, status, pending_interaction: question } = member;
  const [detail, setDetail] = useState<ThreadDetailResponse>();
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const submission = useRef<{ text: string; key: string } | null>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const busy = hasActiveTurn(member);
  const poll = status === "running" || status === "cancel_requested" || member.has_pending_input;
  const steerable = status === "running" && !member.waiting_for && !member.has_pending_input;

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const data = await getThreadDetail(id, controller.signal);
        if (controller.signal.aborted) return;
        setDetail(data);
        setLoadError("");
      } catch (cause) {
        if (controller.signal.aborted) return;
        setLoadError(cause instanceof Error ? cause.message : "Request failed");
      }
      if (poll) timer = setTimeout(load, 4000);
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [id, active, runId, turnId, status, poll, revision]);

  useLayoutEffect(() => {
    const node = scroll.current;
    if (active && node && follow.current) node.scrollTop = node.scrollHeight;
  }, [active, detail]);

  async function command(action: "enqueue" | "steer" | "cancel") {
    const query = draft.trim();
    if (sending || (action !== "cancel" && (!query || question))) return;
    setSending(true);
    setError("");
    try {
      if (action === "cancel") {
        if (!runId || !turnId) return;
        await cancelTurn({ threadId: id, turnId, rootThreadId: tree.root }, runId);
      } else {
        const text = JSON.stringify([query, action]);
        if (submission.current?.text !== text) submission.current = { text, key: crypto.randomUUID() };
        const result = await createAgentRun(query, id, [], undefined, action, submission.current.key);
        if (result.status === "rejected") {
          submission.current = null;
          throw new Error(("error" in result && result.error) || t("Request failed"));
        }
        submission.current = null;
        setDraft("");
        follow.current = true;
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Request failed"));
    } finally {
      setSending(false);
      setRevision((n) => n + 1);
      tree.refresh();
    }
  }

  const disabled = sending || Boolean(question) || status === "cancel_requested" || tree.stopped;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex min-h-11 shrink-0 items-center gap-2 border-b px-3 text-xs text-muted-foreground">
        <span className="min-w-0 flex-1 truncate" title={member.path}>{member.path}</span>
        <span>{t(memberStatus(member))}</span>
        {busy && runId && turnId && (
          <Button size="icon-xs" variant="ghost" aria-label={t("Cancel task")} title={t("Cancel task")}
            onClick={() => void command("cancel")} disabled={sending || status === "cancel_requested"}>
            <Square />
          </Button>
        )}
      </div>
      {loadError && (
        <div className="px-3 text-xs text-destructive" role="alert">{t(loadError)}
          <Button variant="link" size="sm" onClick={() => setRevision((n) => n + 1)}>{t("Retry")}</Button>
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain" ref={scroll}
        onScroll={({ currentTarget: node }) => {
          follow.current = node.scrollHeight - node.scrollTop - node.clientHeight < 48;
        }}>
        <div className="mx-auto grid w-full max-w-[800px] grid-cols-1 gap-4 p-4">
          {detail ? (
            <AgentSessionMessages threadId={id} messages={detail.messages.flatMap(toChatMessages)}
              currentRunId={runId} status={status} active={status === "running"} waiting={Boolean(question)} />
          ) : !loadError && <p className="text-xs text-muted-foreground">{t("Loading session")}</p>}
          {detail?.queued_requests?.map((item) => (
            <p key={item.request_id} className="rounded-lg bg-muted px-3 py-2 text-sm wrap-anywhere">
              <span className="mr-2 text-xs text-muted-foreground">{t("Queued")}</span>{item.content}
            </p>
          ))}
        </div>
      </div>
      <div className="max-h-[65%] shrink-0 overflow-y-auto p-3">
        {error && <p role="alert" className="mb-2 text-sm text-destructive">{error}</p>}
        {question ? active && !tree.stopped && (
          <MemberQuestion key={question.waitpoint_id} root={tree.root} member={member} refresh={tree.refresh} />
        ) : (
          <form className="rounded-xl border bg-card p-2 shadow-sm"
            onSubmit={(event) => { event.preventDefault(); void command("enqueue"); }}>
            <Textarea className="max-h-40 min-h-12 resize-none border-0 px-1 shadow-none focus-visible:ring-0"
              value={draft} onChange={(event) => setDraft(event.target.value)}
              placeholder={t("Message {{name}}", { name: member.name })}
              aria-label={t("Message {{name}}", { name: member.name })}
              disabled={disabled}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  event.currentTarget.form?.requestSubmit();
                }
              }} />
            <div className="flex items-center justify-end gap-1.5">
              {steerable && (
                <Button type="button" size="sm" variant="ghost" disabled={disabled || !draft.trim()}
                  onClick={() => void command("steer")}>{t("Steer")}</Button>
              )}
              <Button type="submit" size="icon-sm" disabled={disabled || !draft.trim()} aria-label={t("Send message")}>
                <ArrowUp />
              </Button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
