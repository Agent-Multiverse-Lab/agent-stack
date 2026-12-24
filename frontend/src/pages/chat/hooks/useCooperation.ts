import { useCallback, useEffect, useState } from "react";

import { getCooperationTree, type CooperationTree, type SessionMember } from "@/api/cooperation";

export function hasActiveTurn(member: SessionMember) {
  return ["queued", "running", "waiting", "cancel_requested"].includes(member.status);
}

export function memberStatus(member: SessionMember) {
  if (member.pending_interaction || member.waiting_for === "human") return "Waiting for your response";
  if (member.waiting_for === "cooperation") return "Waiting for collaborators";
  if (member.status === "cancel_requested") return "Stopping";
  if (member.status === "running") return "In progress";
  if (member.queue_paused) return "Paused";
  if (member.has_pending_input || member.status === "queued") return "Queued";
  if (member.status === "completed") return "Completed";
  if (member.status === "cancelled") return "Cancelled";
  if (member.status === "failed") return "Failed";
  return member.status === "waiting" ? "Waiting" : "Idle";
}

interface Snapshot extends CooperationTree {
  root: string;
}

export function useCooperation(root: string, active: boolean) {
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((n) => n + 1), []);
  const [tabs, setTabs] = useState<string[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const visible = selected !== null;

  useEffect(() => {
    setSnapshot(undefined);
    setError("");
    setTabs([]);
    setSelected(null);
  }, [root]);

  useEffect(() => {
    if (!root) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let failures = 0;
    async function load() {
      try {
        const next = await getCooperationTree(root, controller.signal);
        if (controller.signal.aborted) return;
        setSnapshot({ ...next, root });
        setError("");
        failures = 0;
        // 父轮次结束后，子会话仍可能在运行或等待用户。
        if (!active && !visible && !next.members.some((m) => hasActiveTurn(m) || m.has_pending_input)) return;
      } catch (cause) {
        if (controller.signal.aborted) return;
        failures++;
        if (failures >= 3) setError(cause instanceof Error ? cause.message : "Request failed");
      }
      timer = setTimeout(load, Math.min(30000, 4000 * 2 ** failures));
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [root, active, visible, revision]);

  const members = snapshot?.root === root ? snapshot.members : [];
  const children = members.filter((member) => member.thread_id !== root);
  const questions = children.filter((member) => member.pending_interaction && member.turn_id && member.run_id);
  const opened = tabs.flatMap((id) => children.filter((member) => member.thread_id === id));

  function open(id: string = root) {
    if (id !== root) setTabs((all) => all.includes(id) ? all : [...all, id]);
    setSelected(id);
  }

  function closeTab(id: string) {
    setTabs((all) => all.filter((item) => item !== id));
    if (id === selected) setSelected(root);
  }

  return {
    root, members, children, questions, opened, selected, visible, error,
    stopped: Boolean(snapshot?.root === root && snapshot.stopped),
    refresh, open, closeTab, close: () => setSelected(null),
  };
}

export type Cooperation = ReturnType<typeof useCooperation>;
