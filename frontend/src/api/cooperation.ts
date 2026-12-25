import type { InteractionRequiredResponse } from "@/api/agent-run";
import { sendSessionEvent, sessionPath } from "@/api/agent-session";
import { apiClient } from "@/api/client";

export interface CooperationSession {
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
  root_thread_id: string;
  sessions: CooperationSession[];
  stopped: boolean;
}

export const controlCooperationTree = (sessionId: string, stop: boolean, key: string) =>
  sendSessionEvent(sessionId, {
    type: stop ? "agent.session.tree.stop" : "agent.session.tree.continue",
  }, key);

export const getCooperationTree = (sessionId: string, signal: AbortSignal) =>
  apiClient.apiGet<CooperationTree>(
    `${sessionPath(sessionId)}/cooperation`,
    { requiresAuth: true, signal },
  );
