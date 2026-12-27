import { apiClient } from "@/api/client";

export type KeyAccess = "agents" | "knowledge";

export interface PersonalKey {
  id: number;
  name: string;
  key_prefix: string;
  access_level: KeyAccess;
  is_enabled: boolean;
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
}

type CreateKey = Pick<PersonalKey, "name" | "access_level" | "expires_at"> & { request_id: string };
type KeyUpdate = Pick<PersonalKey, "access_level"> | Pick<PersonalKey, "is_enabled">;

const path = "/api/auth/me/api-keys";

export function listPersonalKeys(expectedAccessToken: string, signal: AbortSignal) {
  return apiClient.apiGet<PersonalKey[]>(path, { requiresAuth: true, expectedAccessToken, signal, cache: "no-store" });
}

export function createPersonalKey(expectedAccessToken: string, payload: CreateKey) {
  return apiClient.apiPost<{ api_key: PersonalKey; secret: string }, CreateKey>(path, payload, {
    requiresAuth: true, expectedAccessToken, cache: "no-store",
  });
}

export async function updatePersonalKey(expectedAccessToken: string, id: number, payload: KeyUpdate): Promise<PersonalKey> {
  const response = await apiClient.apiFetch(`${path}/${id}`, {
    requiresAuth: true, expectedAccessToken, method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return response.json();
}

export function revokePersonalKey(expectedAccessToken: string, id: number) {
  return apiClient.apiDelete(`${path}/${id}`, { requiresAuth: true, expectedAccessToken });
}
