import type { InteractionRequiredResponse } from "@/api/agent-run";
import { sendSessionEvent, sessionPath } from "@/api/agent-session";
import { apiClient } from "@/api/client";

export interface SessionMember {
  thread_id: string;
  path: string;
  name: string;
  agent_id: string;
  title: string;
  parent_thread_id: string | null;
  has_pending_input: boolean;
  queue_paused: boolean;
  waiting_for: string | null;
  turn_id: string | null;
  run_id: string | null;
  status: string;
  pending_interaction: (InteractionRequiredResponse & { waitpoint_id: string }) | null;
}

export interface CooperationTree {
  members: SessionMember[];
  stopped: boolean;
}

export const controlCooperationTree = (root: string, stop: boolean, key: string) =>
  sendSessionEvent(root, {
    type: stop ? "agent.session.tree.stop" : "agent.session.tree.continue",
  }, key);

export const getCooperationTree = (root: string, signal: AbortSignal) =>
  apiClient.apiGet<CooperationTree>(
    `${sessionPath(root)}/cooperation`,
    { requiresAuth: true, signal },
  );
