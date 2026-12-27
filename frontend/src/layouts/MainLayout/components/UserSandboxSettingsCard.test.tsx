import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { SandboxSettings, SandboxStatus } from "@/api/sandbox-settings";
import { saveAccessToken } from "@/api/session";
import i18n from "@/i18n";
import { installBrowserStubs } from "@/test/browserStubs";
import { Settings } from "./Settings";

vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ accessToken: "fixture" }) }));

const user = { id: 1, uid: "alice", email: "alice@example.test", is_admin: false, is_active: true };
const path = "/api/sandbox/settings";
const generation = "a".repeat(64);
const defaults: SandboxSettings = {
  provider: "cube", execute_seconds: 180, idle_seconds: 600, max_execute_seconds: 180, max_idle_seconds: 600, overridden: false,
};
const request = vi.fn<typeof fetch>();
let settings: SandboxSettings;
let status: SandboxStatus;

function click(name: string) {
  fireEvent.click(screen.getByRole("button", { name }));
}

function open() {
  render(<Settings open close={() => {}} user={user} />);
  expect(request).not.toHaveBeenCalled();
  click("Sandbox");
}

beforeEach(async () => {
  installBrowserStubs();
  await i18n.changeLanguage("en");
  saveAccessToken("fixture");
  settings = defaults;
  status = {
    provider: "cube", busy: false, active_operations: 0, active_runs: [], unavailable: false,
    instances: [{ generation, scope: "user", state: "paused" }],
  };
  request.mockImplementation(async (url, init) => {
    expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer fixture");
    if (url === path + "/status") return Response.json(status);
    if (url === path) {
      if (init?.method === "PUT") settings = { ...settings, ...JSON.parse(String(init.body)), overridden: true };
      if (init?.method === "DELETE") settings = defaults;
      return Response.json(settings);
    }
    if (url === path + "/" + generation + "/disk-usage" && init?.method === "POST") {
      return Response.json({ used_bytes: 1048576, available_bytes: 2097152 });
    }
    if (url === path + "/" + generation + "/rebuild" && init?.method === "POST") {
      status = { ...status, instances: [] };
      return new Response(null, { status: 204 });
    }
    throw new Error("Unexpected request");
  });
  vi.stubGlobal("fetch", request);
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it("validates limits, preserves drafts during refresh and saves only the preferences", async () => {
  open();
  const command = await screen.findByLabelText("Command timeout (seconds)");
  const idle = screen.getByLabelText("Sleep after inactivity (seconds)");
  const save = screen.getByRole("button", { name: "Save changes" });
  for (const value of ["0", "181", "1.5", ""]) {
    fireEvent.change(command, { target: { value } });
    expect(save.hasAttribute("disabled")).toBe(true);
  }
  fireEvent.change(command, { target: { value: "20" } });
  fireEvent.change(idle, { target: { value: "190" } });
  expect(save.hasAttribute("disabled")).toBe(true);
  fireEvent.change(idle, { target: { value: "220" } });
  status = { ...status, instances: [{ generation, scope: "user", state: "running", idle_seconds_left: 65 }] };
  click("Refresh instances");
  await screen.findByText(/Sleeps in 1:0/);
  expect(screen.getByDisplayValue("20")).toBe(command);
  fireEvent.click(save);
  await screen.findByText("Saved");
  expect(request).toHaveBeenCalledWith(path, expect.objectContaining({
    method: "PUT", body: JSON.stringify({ execute_seconds: 20, idle_seconds: 220 }),
  }));
  click("Restore deployment defaults");
  expect(await screen.findByDisplayValue("600")).toBe(idle);
  expect(screen.getByDisplayValue("180")).toBe(command);
});

it("checks disk only on demand, drops old readings and requires confirmation for the current generation", async () => {
  open();
  await screen.findByText("Sleeping");
  expect(request.mock.calls.some(([url]) => String(url).includes("disk-usage"))).toBe(false);
  click("Check disk usage");
  await screen.findByText(/1 MiB used · 2 MiB available/);
  await waitFor(() => expect(screen.getByText("Rebuild").hasAttribute("disabled")).toBe(false));
  click("Rebuild");
  click("Cancel");
  expect(request.mock.calls.some(([url]) => String(url).includes("rebuild"))).toBe(false);
  click("Rebuild");
  click("Confirm rebuild");
  await screen.findByText("No environment created yet.");
  expect(screen.queryByText(/1 MiB used/)).toBeNull();
  expect(request).toHaveBeenCalledWith(path + "/" + generation + "/rebuild", expect.objectContaining({ method: "POST" }));
});

it("shows busy runs, prevents destructive actions and distinguishes unavailable from empty", async () => {
  status = { ...status, busy: true, active_runs: [{ id: "run", thread_id: "x/y", status: "cancel_requested" }] };
  open();
  expect((await screen.findByRole("link", { name: "View chat" })).getAttribute("href")).toBe("/c/x%2Fy");
  expect(screen.getByText("Cancelling")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Rebuild" }).hasAttribute("disabled")).toBe(true);
  status = { ...status, instances: [], unavailable: true };
  click("Refresh instances");
  await screen.findByText("Cannot read environment status. Refresh to try again.");
  expect(screen.queryByText("No environment created yet.")).toBeNull();
});

it("hides persistent controls for Docker and blocks writes after session replacement", async () => {
  settings = { ...defaults, provider: "docker", idle_seconds: null, max_idle_seconds: null };
  status = { ...status, provider: "docker", instances: [{ generation, scope: "run", state: "running" }] };
  open();
  await screen.findByText("Running");
  expect(screen.queryByText("Rebuild")).toBeNull();
  expect(screen.queryByText("Check disk usage")).toBeNull();
  expect(screen.queryByLabelText("Sleep after inactivity (seconds)")).toBeNull();
  const input = await screen.findByLabelText("Command timeout (seconds)");
  fireEvent.change(input, { target: { value: "12" } });
  saveAccessToken("different");
  click("Save changes");
  await screen.findByText("Cannot save sandbox preferences. Check your limits and try again.");
  expect(screen.getByDisplayValue("12")).toBe(input);
  expect(request.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(false);
});
