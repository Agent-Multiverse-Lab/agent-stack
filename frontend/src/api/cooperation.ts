import type { InteractionRequiredResponse } from "@/api/agent-run";
import { AgentSessionCommandType, sendSessionEvent, sessionPath } from "@/api/agent-session";
import { apiClient } from "@/api/client";

export interface CooperationLimits {
  max_cooperation_depth: number;
  max_cooperation_concurrency: number;
}

export interface CooperationSettings extends CooperationLimits {
  overridden: boolean;
}

const settingsPath = "/api/agent/settings/cooperation";

export const getCooperationSettings = (signal: AbortSignal) =>
  apiClient.apiGet<CooperationSettings>(settingsPath, { requiresAuth: true, signal });

export const saveCooperationSettings = async (limits: CooperationLimits): Promise<CooperationSettings> => {
  const response = await apiClient.apiFetch(settingsPath, {
    method: "PUT",
    requiresAuth: true,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(limits),
  });
  return response.json();
};

export const resetCooperationSettings = () =>
  apiClient.apiDelete<CooperationSettings>(settingsPath, { requiresAuth: true });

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
    type: stop ? AgentSessionCommandType.TREE_STOP : AgentSessionCommandType.TREE_CONTINUE,
  }, key);

export const getCooperationTree = (sessionId: string, signal: AbortSignal) =>
  apiClient.apiGet<CooperationTree>(
    `${sessionPath(sessionId)}/cooperation`,
    { requiresAuth: true, signal },
  );
