import { apiClient } from "@/api/client";

export type WebOperation = "search" | "fetch";
export type WebProviderId = "tavily" | "deepseek" | "doubao";

export interface WebProvider {
  id: WebProviderId;
  name: string;
  environment: string;
  supports_fetch: boolean;
  source: "database" | "environment" | "none";
}

type Selection = { selected: WebProviderId | null; effective: WebProviderId | null };

export interface WebSettings {
  providers: WebProvider[];
  search: Selection;
  fetch: Selection;
}

const path = "/api/agent/settings/web-search";

export const getWebSettings = (signal: AbortSignal) =>
  apiClient.apiGet<WebSettings>(path, { requiresAuth: true, signal });

async function update(route: string, payload: { api_key: string } | { provider: WebProviderId | null }): Promise<WebSettings> {
  const response = await apiClient.apiFetch(path + route, {
    method: "PUT",
    requiresAuth: true,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return response.json();
}

export const saveWebKey = (provider: WebProviderId, key: string) => update("/keys/" + provider, { api_key: key });

export const saveWebDefault = (operation: WebOperation, provider: WebProviderId | null) =>
  update("/defaults/" + operation, { provider });

export function testWebProvider(provider: WebProviderId, operation: WebOperation, draft?: string) {
  const payload = { provider, operation, api_key: draft };
  return apiClient.apiPost<{ passed: boolean }, typeof payload>(path + "/test", payload, { requiresAuth: true });
}
