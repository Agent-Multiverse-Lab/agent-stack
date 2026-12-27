import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { clearAccessToken, saveAccessToken } from "@/api/session";
import i18n from "@/i18n";
import { installBrowserStubs } from "@/test/browserStubs";
import { AgentEnvSettingsCard } from "./AgentEnvSettingsCard";
import { Settings } from "./Settings";

vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ accessToken: "test-session" }) }));

const request = vi.fn<typeof fetch>();
const path = "/api/auth/me/agent-env";
const button = (name: string) => screen.getByRole("button", { name });
const click = (name: string) => fireEvent.click(button(name));
const fill = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });

beforeEach(async () => {
  installBrowserStubs();
  vi.stubGlobal("fetch", request);
  saveAccessToken("test-session");
  await i18n.changeLanguage("en");
});

afterEach(() => {
  cleanup();
  clearAccessToken();
  vi.unstubAllGlobals();
  request.mockReset();
});

it("opens the personal settings section and submits null for untouched secrets, omitting deletions", async () => {
  request.mockResolvedValueOnce(Response.json({ names: ["A", "B", "C"], revision: 7 }))
    .mockResolvedValueOnce(Response.json({ names: ["A", "B", "D"], revision: 8 }));
  const user = { id: 7, uid: "user", email: "user@example.test", is_active: true, is_admin: false };
  render(<Settings user={user} open close={() => {}} />);
  expect(request).not.toHaveBeenCalled();
  click("Environment variables");
  const saved = await screen.findByLabelText("Value for A") as HTMLInputElement;
  expect(saved.readOnly).toBe(true);
  expect(saved.value).toBe("");
  expect(saved.placeholder).toBe("••••••••");
  expect(request.mock.calls[0][0]).toBe(path);
  expect(new Headers(request.mock.calls[0][1]?.headers).get("Authorization")).toBe("Bearer test-session");
  click("Replace B");
  fill("Value for B", "sensitive draft");
  click("Remove variable C");
  click("Add variable");
  fill("Variable name 3", "A");
  expect(screen.getByText("Variable names must be unique.")).toBeTruthy();
  expect(button("Save settings").hasAttribute("disabled")).toBe(true);
  fill("Variable name 3", "D");
  fill("Value for D", "  value  ");
  expect(screen.getByLabelText("Value for D").getAttribute("type")).toBe("password");
  expect(button("Verify settings").hasAttribute("disabled")).toBe(true);
  click("Save settings");
  await screen.findByText("Saved");
  const [url, options] = request.mock.calls[1];
  expect(url).toBe(path);
  expect(options?.method).toBe("PUT");
  expect(JSON.parse(String(options?.body))).toEqual({ revision: 7, env: { A: null, B: "sensitive draft", D: "  value  " } });
  expect(screen.queryByDisplayValue("sensitive draft")).toBeNull();
  expect(screen.queryByDisplayValue("  value  ")).toBeNull();
  expect(screen.getAllByPlaceholderText("••••••••")).toHaveLength(3);
});

it("blocks a write when another tab has switched accounts", async () => {
  request.mockResolvedValueOnce(Response.json({ names: [], revision: 0 }));
  render(<AgentEnvSettingsCard />);
  await screen.findByText("No environment variables.");
  click("Add variable");
  fill("Variable name 1", "TOKEN");
  fill("Value for TOKEN", "private draft");
  saveAccessToken("different-session");
  click("Save settings");
  await screen.findByText("Your session changed. Reload before trying again.");
  expect(request).toHaveBeenCalledTimes(1);
});

it("checks the saved revision and discards stale replies when editing", async () => {
  let finish!: (response: Response) => void;
  const result = { matches: { A: true, B: false }, revision: 2, verified_at: "2026-12-27T01:00:00Z" };
  request.mockResolvedValueOnce(Response.json({ names: ["A", "B"], revision: 2 }))
    .mockResolvedValueOnce(Response.json(result))
    .mockResolvedValueOnce(Response.json({ ...result, revision: 3 }))
    .mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve; }));
  render(<AgentEnvSettingsCard />);
  await screen.findByLabelText("Value for A");
  click("Verify settings");
  await screen.findByText("In effect");
  expect(screen.getByText("Not in effect")).toBeTruthy();
  expect(request.mock.calls[1][0]).toBe(path + "/verify");
  expect(request.mock.calls[1][1]?.method).toBe("POST");
  expect(request.mock.calls[1][1]?.body).toBeUndefined();
  click("Verify settings");
  await screen.findByText("Variables changed. Refresh before verifying.");
  expect(screen.queryByText("In effect")).toBeNull();
  click("Verify settings");
  click("Replace A");
  await act(async () => finish(Response.json(result)));
  expect(screen.queryByText("In effect")).toBeNull();
  expect(request.mock.calls[3][1]?.signal?.aborted).toBe(true);
  click("Keep saved A");
  expect(button("Save settings").hasAttribute("disabled")).toBe(true);
});

it("retries a failed read, preserves unsaved edits on conflict and supports clearing all variables", async () => {
  request.mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce(Response.json({ names: ["TOKEN"], revision: 1 }))
    .mockResolvedValueOnce(Response.json({}, { status: 409 }))
    .mockResolvedValueOnce(Response.json({ names: [], revision: 2 }));
  render(<AgentEnvSettingsCard />);
  await screen.findByText("Unable to load environment variables.");
  expect(button("Add variable").hasAttribute("disabled")).toBe(true);
  click("Refresh");
  await screen.findByLabelText("Value for TOKEN");
  click("Replace TOKEN");
  fill("Value for TOKEN", "changed");
  click("Save settings");
  await screen.findByText("Variables changed. Discard edits and refresh.");
  expect(screen.getByDisplayValue("changed")).toBeTruthy();
  click("Discard edits");
  click("Remove variable TOKEN");
  click("Save settings");
  await screen.findByText("Saved");
  expect(JSON.parse(String(request.mock.calls[3][1]?.body))).toEqual({ revision: 1, env: {} });
  expect(screen.getByText("No environment variables.")).toBeTruthy();
  expect(button("Verify settings").hasAttribute("disabled")).toBe(true);
});
