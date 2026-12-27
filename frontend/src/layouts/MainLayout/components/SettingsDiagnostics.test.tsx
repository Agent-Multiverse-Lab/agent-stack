import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { getDiagnostics, type Diagnostics } from "@/api/diagnostics";
import { ChatDiagnostics } from "@/context/ChatDiagnostics";
import { SettingsDiagnostics } from "./SettingsDiagnostics";

vi.mock("@/api/diagnostics", () => ({ getDiagnostics: vi.fn() }));

const admin = { id: 1, uid: "mine", email: "me@test", is_active: true, is_admin: true };
const data: Diagnostics = {
  sampled_at: "2026-12-27T06:10:00Z",
  settings: { max_jobs: 4, debug_key: true },
  events: [
    { level: "WARN", time: "2026-12-27T06:00:00Z", method: "POST", route: "/api/one", status: 422, duration_ms: 7 },
    { level: "INFO", time: "2026-12-27T06:01:00Z", method: "GET", route: "/api/two", status: 200, duration_ms: 18 },
  ],
};
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.resetAllMocks();
  localStorage.clear();
});

it("filters and clears local entries, shows config and the current user, and switches chat inspection", async () => {
  const change = vi.fn();
  vi.mocked(getDiagnostics).mockResolvedValue(data);
  render(<ChatDiagnostics.Provider value={{ enabled: false, change }}><SettingsDiagnostics user={admin} /></ChatDiagnostics.Provider>);
  await screen.findByText(/api\/one/);
  click("WARN");
  expect(screen.queryByText(/api\/one/)).toBeNull();
  expect(screen.getByText(/api\/two/)).toBeTruthy();
  click("Clear view");
  expect(screen.queryByText(/api\/two/)).toBeNull();
  click("Runtime settings");
  fireEvent.change(screen.getByLabelText("Filter diagnostics"), { target: { value: "jobs" } });
  expect(screen.getByText("max_jobs")).toBeTruthy();
  expect(screen.queryByText("debug_key")).toBeNull();
  click("Current session");
  expect(screen.getByText(admin.email)).toBeTruthy();
  fireEvent.click(screen.getByRole("switch"));
  expect(change.mock.calls[0][0]).toBe(true);
});

it("never displays access tokens or unrelated accounts and resets only the confirmed preference", async () => {
  vi.mocked(getDiagnostics).mockResolvedValue(data);
  localStorage.setItem("am.display-name.mine", "Mine");
  localStorage.setItem("am.display-name.other", "Other");
  localStorage.setItem("au.access_token", "secret");
  render(<SettingsDiagnostics user={admin} />);
  await screen.findByText(/api\/one/);
  click("Browser storage");
  expect(screen.queryByText(/Other|secret|access_token/)).toBeNull();
  expect(screen.getByText("Mine")).toBeTruthy();
  const resetName = () => fireEvent.click(screen.getAllByRole("button", { name: "Reset" }).at(-1)!);
  resetName();
  click("Cancel");
  expect(localStorage.getItem("am.display-name.mine")).toBe("Mine");
  resetName();
  click("Confirm reset");
  expect(localStorage.getItem("am.display-name.mine")).toBeNull();
  expect(localStorage.getItem("au.access_token")).toBe("secret");
  expect(localStorage.getItem("am.display-name.other")).toBe("Other");
  click("Test prompts");
  click("Advanced");
  click("Workspace");
  expect(screen.getByText(/Compare two Markdown/)).toBeTruthy();
  expect(screen.queryByText(/top-level folders/)).toBeNull();
});

it("stops five-second refresh when closed and hides stale data on permission failures", async () => {
  vi.useFakeTimers();
  vi.mocked(getDiagnostics).mockResolvedValue(data);
  const view = render(<SettingsDiagnostics user={admin} />);
  await act(async () => click("Refresh every 5s"));
  expect(screen.getByText(/api\/one/)).toBeTruthy();
  const count = vi.mocked(getDiagnostics).mock.calls.length;
  vi.mocked(getDiagnostics).mockRejectedValue(new Error("private"));
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(screen.getByRole("alert")).toBeTruthy();
  expect(screen.queryByText(/private|api\/one/)).toBeNull();
  view.unmount();
  await vi.advanceTimersByTimeAsync(10000);
  expect(vi.mocked(getDiagnostics).mock.calls.length).toBe(count + 2);
  expect(vi.mocked(getDiagnostics).mock.calls.at(-1)![0].aborted).toBe(true);
});
