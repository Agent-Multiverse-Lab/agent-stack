import { apiClient } from "@/api/client";

type Provider = "cube" | "docker";

export interface SandboxPreferences {
  execute_seconds: number;
  idle_seconds: number | null;
}

export interface SandboxSettings extends SandboxPreferences {
  provider: Provider;
  max_execute_seconds: number;
  max_idle_seconds: number | null;
  overridden: boolean;
}

export interface SandboxInstance {
  generation: string;
  idle_seconds_left?: number | null;
  scope: "run" | "user" | "user-agent" | "workdir";
  state: "running" | "idle" | "releasing" | "paused" | "creating" | "pausing" | "resuming" | "failed" | "unknown";
}

export interface SandboxStatus {
  provider: Provider;
  instances: SandboxInstance[];
  busy: boolean;
  active_operations: number;
  active_runs: { id: string; thread_id: string; status: string }[];
  unavailable: boolean;
}

export interface SandboxDisk {
  used_bytes: number;
  available_bytes: number;
}

const path = "/api/sandbox/settings";

export function sandboxSettingsClient(expectedAccessToken: string) {
  const auth = { requiresAuth: true, expectedAccessToken };
  return {
    get: (signal: AbortSignal) => apiClient.apiGet<SandboxSettings>(path, { ...auth, signal, cache: "no-store" }),
    save: async (value: SandboxPreferences): Promise<SandboxSettings> => {
      const response = await apiClient.apiFetch(path, {
        ...auth, method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(value),
      });
      return response.json();
    },
    reset: () => apiClient.apiDelete<SandboxSettings>(path, auth),
    status: (signal: AbortSignal) => apiClient.apiGet<SandboxStatus>(path + "/status", { ...auth, signal, cache: "no-store" }),
    disk: (id: string) => apiClient.apiPost<SandboxDisk>(path + "/" + encodeURIComponent(id) + "/disk-usage", undefined, auth),
    rebuild: (id: string) => apiClient.apiPost<void>(path + "/" + encodeURIComponent(id) + "/rebuild", undefined, auth),
  };
}

export type SandboxSettingsClient = ReturnType<typeof sandboxSettingsClient>;
