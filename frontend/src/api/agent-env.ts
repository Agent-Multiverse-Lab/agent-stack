import { apiClient } from "@/api/client";

export interface AgentEnvironment {
  revision: number;
  names: string[];
}

export interface EnvironmentVerification {
  revision: number;
  verified_at: string;
  matches: Record<string, boolean>;
}

const path = "/api/auth/me/agent-env";

export const getAgentEnvironment = (expectedAccessToken: string, signal: AbortSignal) =>
  apiClient.apiGet<AgentEnvironment>(path, { requiresAuth: true, expectedAccessToken, signal });

export async function saveAgentEnvironment(
  expectedAccessToken: string,
  revision: number,
  env: Record<string, string | null>,
): Promise<AgentEnvironment> {
  const response = await apiClient.apiFetch(path, {
    requiresAuth: true,
    expectedAccessToken,
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision, env }),
  });
  return response.json();
}

export const verifyAgentEnvironment = (expectedAccessToken: string, signal: AbortSignal) =>
  apiClient.apiPost<EnvironmentVerification>(path + "/verify", undefined, { requiresAuth: true, expectedAccessToken, signal });
