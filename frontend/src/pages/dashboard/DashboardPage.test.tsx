import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ApiError, apiClient } from "@/api/client";
import type { DashboardStats } from "@/api/dashboard";
import { AppSidebar } from "@/components/app-sidebar";
import { SidebarProvider } from "@/components/ui/sidebar";
import i18n from "@/i18n";
import DashboardPage from "@/pages/dashboard/DashboardPage";
import { installBrowserStubs } from "@/test/browserStubs";

const user = { uid: "test", email: "admin@example.test", is_admin: true };
vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ user }) }));
vi.mock("@/context/projects", () => ({ useProjects: () => ({ projects: [], newChatUrl: "/" }) }));

const stats: DashboardStats = {
  start_date: "2026-12-14", end_date: "2026-12-27",
  usage: {
    total_users: 6, new_users: 1, active_users: 2, new_sessions: 3, total_sessions: 12, messages: 10,
    model_calls: 4, reported_calls: 2, input_tokens: 13, output_tokens: 5, total_tokens: 18,
    daily: Array.from({ length: 14 }, (_, index) => ({
      date: `2026-12-${14 + index}`, active_users: index ? 0 : 2, new_sessions: index ? 0 : 3,
      tool_calls: index ? 0 : 4, model_calls: index ? 0 : 4, reported_calls: index ? 0 : 2, total_tokens: index ? 0 : 18,
    })),
    tools: {
      total_calls: 4, successful_calls: 3, failed_calls: 1,
      top: [{ name: "knowledge_search", calls: 4, successful_calls: 3, failed_calls: 1 }],
    },
  },
  agents: [{ name: "Research agent", sessions: 3 }],
  knowledge: {
    total_knowledge_bases: 3, total_files: 4, total_chunks: 100, total_storage_size: 2048,
    new_knowledge_bases: 1, new_files: 2, file_type_distribution: { PDF: 2, Word: 2 },
    knowledge_bases_by_type: { Milvus: 3 },
  },
};

function mount(path = "/dashboard") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <SidebarProvider>
        <AppSidebar onProfile={vi.fn()} onSettings={vi.fn()} onSearch={vi.fn()} />
        <Routes>
          <Route path="/" element={<h1>Chat workspace</h1>} />
          <Route path="/dashboard" element={<DashboardPage />} />
        </Routes>
      </SidebarProvider>
    </MemoryRouter>,
  );
}

beforeEach(async () => {
  installBrowserStubs();
  await i18n.changeLanguage("en");
  user.is_admin = true;
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("hides both navigation and dashboard data on a direct member visit", async () => {
  user.is_admin = false;
  const get = vi.spyOn(apiClient, "apiGet");
  mount();
  expect(await screen.findByRole("heading", { name: "Chat workspace" })).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Dashboard" })).toBeNull();
  expect(get).not.toHaveBeenCalled();
});

it("leaves the dashboard when the server revokes access", async () => {
  vi.spyOn(apiClient, "apiGet").mockRejectedValue(new ApiError("forbidden", 403));
  mount();
  expect(await screen.findByRole("heading", { name: "Chat workspace" })).toBeTruthy();
  expect(screen.queryByText("Usage overview")).toBeNull();
});

it("shows scoped and inventory totals and inspects daily values without another request", async () => {
  const get = vi.spyOn(apiClient, "apiGet").mockResolvedValue(stats);
  mount();
  expect(await screen.findByText("knowledge_search")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Dashboard" }).getAttribute("aria-current")).toBe("page");
  expect(get).toHaveBeenCalledWith("/api/dashboard/stats?days=14", { requiresAuth: true, signal: expect.any(AbortSignal) });
  expect(screen.getByText("Research agent")).toBeTruthy();
  expect(screen.getAllByText("75%")).toHaveLength(2);
  expect(screen.getByText("2 KB")).toBeTruthy();
  expect(screen.getByText("New knowledge bases 1 · New files 2")).toBeTruthy();
  expect(screen.getByText("Token usage reported for 2 of 4 calls")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /Reported tokens/ }));
  const slider = screen.getByRole("slider");
  expect(slider.getAttribute("aria-valuetext")).toContain("No usage reported");
  fireEvent.keyDown(slider, { key: "Home" });
  expect(slider.getAttribute("aria-valuetext")).toBe("2026-12-14 · 18");
  expect(get).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Refresh statistics" }));
  expect(await screen.findByRole("button", { name: /Reported tokens/, pressed: true })).toBeTruthy();
  expect(get).toHaveBeenCalledTimes(2);
});

it("aborts stale ranges, retries in place and distinguishes unavailable usage from zero", async () => {
  let finish!: (value: DashboardStats) => void;
  const pending = new Promise<DashboardStats>((resolve) => { finish = resolve; });
  const empty: DashboardStats = {
    ...stats, agents: [],
    usage: {
      ...stats.usage, reported_calls: 0, total_tokens: 0, input_tokens: 0, output_tokens: 0,
      daily: stats.usage.daily.map((day) => ({ ...day, reported_calls: 0, total_tokens: 0, tool_calls: 0 })),
      tools: { total_calls: 0, successful_calls: 0, failed_calls: 0, top: [] },
    },
    knowledge: { ...stats.knowledge, total_files: 0, file_type_distribution: {} },
  };
  const get = vi.spyOn(apiClient, "apiGet").mockReturnValueOnce(pending)
    .mockRejectedValueOnce(new Error("private failure details")).mockResolvedValue(empty);
  mount();
  fireEvent.click(screen.getByRole("button", { name: "7 days" }));
  expect(get.mock.calls[0][1].signal?.aborted).toBe(true);
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(screen.queryByText("private failure details")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("No tool calls in this period.")).toBeTruthy();
  expect(screen.getByText("No files in knowledge bases.")).toBeTruthy();
  expect(screen.getByRole("button", { name: /Reported tokens —/ })).toBeTruthy();
  await act(async () => finish(stats));
  expect(screen.queryByText("knowledge_search")).toBeNull();
  expect(get.mock.calls.map(([path]) => path)).toEqual([14, 7, 7].map((n) => `/api/dashboard/stats?days=${n}`));
  fireEvent.click(screen.getByRole("button", { name: "Reported tokens —" }));
  expect(screen.getByText("Reported daily average").nextElementSibling?.textContent).toBe("—");
  expect(screen.getByText("Reported daily peak").nextElementSibling?.textContent).toBe("—");
  expect(screen.queryByRole("slider")).toBeNull();
});

it("keeps the period total exact and divides reported usage by every day in the selected range", async () => {
  const total = 123_456_789;
  vi.spyOn(apiClient, "apiGet").mockResolvedValue({
    ...stats,
    usage: {
      ...stats.usage, total_tokens: total, input_tokens: 11_000_000, output_tokens: total - 11_000_000,
      daily: stats.usage.daily.map((day, index) => ({ ...day, total_tokens: index ? 0 : total })),
    },
  });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Reported tokens 123,456,789" }));
  expect(screen.getByText("Partial reporting")).toBeTruthy();
  expect(screen.getByText("11.0M input · 112M output")).toBeTruthy();
  expect(screen.getByText("Reported daily average").nextElementSibling?.textContent).toBe("8.82M");
  const peak = screen.getByText("Reported daily peak").nextElementSibling;
  expect(peak?.textContent).toBe("123M");
  expect(peak?.getAttribute("title")).toBe("123,456,789");
  const slider = screen.getByRole("slider");
  fireEvent.keyDown(slider, { key: "Home" });
  expect(slider.getAttribute("aria-valuetext")).toBe("2026-12-14 · 123,456,789");
});

it("shows a genuine reported zero and keeps the user average separate from unique users", async () => {
  vi.spyOn(apiClient, "apiGet").mockResolvedValue({
    ...stats,
    usage: {
      ...stats.usage, reported_calls: 4, total_tokens: 0, input_tokens: 0, output_tokens: 0,
      daily: stats.usage.daily.map((day) => ({
        ...day, total_tokens: 0, reported_calls: day.model_calls, active_users: 2,
      })),
    },
  });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Total tokens 0" }));
  expect(screen.getByText("Fully reported")).toBeTruthy();
  expect(screen.getByText("Reported token usage is zero.")).toBeTruthy();
  expect(screen.getByText("Daily average").nextElementSibling?.textContent).toBe("0");
  fireEvent.click(screen.getByRole("button", { name: "Active users 2" }));
  expect(screen.getByText("Daily average").nextElementSibling?.textContent).toBe("2");
  expect(screen.getByRole("list", { name: "Daily active users" }).children.length).toBe(14);
});

it("loads feedback on demand and returns to the existing overview without reloading statistics", async () => {
  const get = vi.spyOn(apiClient, "apiGet").mockResolvedValueOnce(stats)
    .mockResolvedValueOnce({ items: [{ rating: "like", reason: "Useful" }], next_before: null });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: /Reported tokens/ }));
  fireEvent.click(screen.getByRole("tab", { name: "Answer feedback" }));
  expect(await screen.findByText("Useful")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Refresh statistics" })).toBeNull();
  fireEvent.click(screen.getByRole("tab", { name: "System overview" }));
  expect(await screen.findByRole("button", { name: /Reported tokens/, pressed: true })).toBeTruthy();
  expect(get.mock.calls.map(([url]) => url)).toEqual([
    "/api/dashboard/stats?days=14", "/api/agent/settings/answer-feedback?limit=20",
  ]);
});

it("does not load statistics when opening feedback directly", async () => {
  const get = vi.spyOn(apiClient, "apiGet").mockResolvedValue({ items: [], next_before: null });
  mount("/dashboard?tab=feedback");
  expect(await screen.findByText("No feedback yet.")).toBeTruthy();
  expect(get.mock.calls.map(([url]) => url)).toEqual(["/api/agent/settings/answer-feedback?limit=20"]);
});
