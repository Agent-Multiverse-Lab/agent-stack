import { useCallback, useEffect, useState } from "react";

import { ApiError } from "@/api/client";
import { getCooperationTree, type CooperationTree, type CooperationSession } from "@/api/cooperation";

const NON_RECOVERABLE_STATUSES = new Set([401, 403, 404]);
const MAX_CONSECUTIVE_FAILURES = 5;

export function hasActiveTurn(session: CooperationSession) {
  return ["queued", "running", "waiting", "cancel_requested"].includes(session.status);
}

export function sessionStatus(session: CooperationSession) {
  if (session.pending_interaction || session.waiting_for === "human") return "Waiting for your response";
  if (session.waiting_for === "cooperation") return "Waiting for collaborators";
  if (session.status === "cancel_requested") return "Stopping";
  if (session.status === "running") return "In progress";
  if (session.queue_paused) return "Paused";
  if (session.has_pending_input || session.status === "queued") return "Queued";
  if (session.status === "completed") return "Completed";
  if (session.status === "cancelled") return "Cancelled";
  if (session.status === "failed") return "Failed";
  return session.status === "waiting" ? "Waiting" : "Idle";
}

interface Snapshot extends CooperationTree {
  currentId: string;
  target: string | null;
}

interface Navigation {
  target: string | null;
  select: (id: string | null) => void;
  navigateToSession: (id: string) => Promise<void>;
}

export function useCooperation(currentId: string, active: boolean, navigation?: Navigation) {
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((n) => n + 1), []);
  const [tabs, setTabs] = useState<string[]>([]);
  const [localTab, setLocalTab] = useState<string | null>(null);
  const target = navigation?.target ?? null;
  const requested = navigation ? target : localTab;
  const select = navigation?.select ?? setLocalTab;
  const visible = Boolean(currentId) && requested !== null;

  useEffect(() => {
    setSnapshot(undefined);
    setError("");
    setTabs([]);
    setLocalTab(null);
  }, [currentId]);

  useEffect(() => {
    if (!currentId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let failures = 0;
    async function load() {
      try {
        const next = await getCooperationTree(currentId, controller.signal);
        if (controller.signal.aborted) return;
        setSnapshot({ ...next, currentId, target });
        setError("");
        failures = 0;
        // 当前会话结束后，其他会话仍可能在运行或等待用户。
        if (!active && !visible && !next.sessions.some((m) => hasActiveTurn(m) || m.has_pending_input)) return;
      } catch (cause) {
        if (controller.signal.aborted) return;
        const message = cause instanceof Error ? cause.message : "Request failed";
        if (cause instanceof ApiError && NON_RECOVERABLE_STATUSES.has(cause.status)) {
          setError(message);
          return;
        }
        failures++;
        if (failures >= 3) setError(message);
        if (failures >= MAX_CONSECUTIVE_FAILURES) return;
      }
      timer = setTimeout(load, Math.min(30000, 4000 * 2 ** failures));
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [currentId, active, visible, revision, target]);

  const tree = snapshot?.currentId === currentId ? snapshot : undefined;
  const sessions = tree?.sessions ?? [];
  const otherSessions = sessions.filter((session) => session.thread_id !== currentId);
  const questions = otherSessions.filter((session) => session.pending_interaction && session.turn_id && session.run_id);
  // URL 和工具结果都只是定位信息，标签只能从当前用户可访问的树中创建。
  const selected = requested === currentId || otherSessions.some((s) => s.thread_id === requested)
    ? requested : null;
  useEffect(() => {
    if (!selected || selected === currentId) return;
    setTabs((all) => all.includes(selected) ? all : [...all, selected]);
  }, [currentId, selected]);

  const opened = tabs.flatMap((id) => otherSessions.filter((session) => session.thread_id === id));

  function open(id: string = currentId) {
    select(id);
  }

  function closeTab(id: string) {
    setTabs((all) => all.filter((item) => item !== id));
    if (id === selected) select(currentId);
  }

  return {
    currentId, sessions, otherSessions, questions, opened, selected, visible, error,
    rootId: tree?.root_thread_id,
    missingTarget: target !== null && tree?.target === target && selected === null,
    stopped: Boolean(tree?.stopped),
    refresh, open, closeTab, close: () => select(null),
    navigateToSession: navigation?.navigateToSession ?? (async (id: string) => open(id)),
  };
}

export type Cooperation = ReturnType<typeof useCooperation>;
