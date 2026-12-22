import type { InteractionRequiredResponse } from "@/api/agent-run";
import { sessionPath } from "@/api/agent-session";
import { apiClient } from "@/api/client";

export interface SessionMember {
  thread_id: string;
  path: string;
  turn_id: string | null;
  run_id: string | null;
  status: string;
  pending_interaction: (InteractionRequiredResponse & { waitpoint_id: string }) | null;
}

export const getCooperationTree = (root: string, signal: AbortSignal) =>
  apiClient.apiGet<{ members: SessionMember[] }>(
    `${sessionPath(root)}/cooperation`,
    { requiresAuth: true, signal },
  );
