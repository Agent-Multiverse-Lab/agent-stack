import type { UserResponse } from "@/api/auth";
import { apiClient } from "@/api/client";

const usersPath = "/api/admin/users";
export const usersPageSize = 20;

export interface UserPage {
  items: UserResponse[];
  total: number;
}

export interface UserQuery {
  q: string;
  page: number;
  is_active?: boolean;
}

export function listUsers({ q, page, is_active }: UserQuery, signal: AbortSignal) {
  const params = new URLSearchParams({ page: String(page), page_size: String(usersPageSize) });
  if (q) params.set("q", q);
  if (is_active !== undefined) params.set("is_active", String(is_active));
  return apiClient.apiGet<UserPage>(`${usersPath}?${params}`, { requiresAuth: true, signal });
}

export async function setUserActive(id: number, isActive: boolean): Promise<UserResponse> {
  const response = await apiClient.apiFetch(`${usersPath}/${id}`, {
    requiresAuth: true,
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ is_active: isActive }),
  });
  return response.json();
}
