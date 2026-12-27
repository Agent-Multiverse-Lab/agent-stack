import { apiClient } from "@/api/client";

export type TraceEvent = {
  time: string;
  method: string;
  level: "INFO" | "WARN" | "ERROR";
  route: string;
  status: number;
  duration_ms: number;
};

export type Diagnostics = {
  sampled_at: string;
  settings: Record<string, boolean | number | string>;
  events: TraceEvent[];
};

export const getDiagnostics = (signal: AbortSignal) =>
  apiClient.apiGet<Diagnostics>("/api/dashboard/diagnostics", { requiresAuth: true, signal });
