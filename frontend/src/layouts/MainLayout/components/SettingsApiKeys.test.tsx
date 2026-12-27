import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { saveAccessToken } from "@/api/session";
import { AuthProvider } from "@/context/AuthContext";
import { installBrowserStubs } from "@/test/browserStubs";
import { Settings } from "./Settings";

const path = "/api/auth/me/api-keys";
const user = { id: 1, uid: "member", email: "member@example.com", is_admin: false, is_active: true };
const key = {
  id: 7, name: "Docs", key_prefix: "amk_abcdefgh", access_level: "agents",
  is_enabled: true, created_at: "2026-01-01T00:00:00Z", expires_at: null, last_used_at: null,
};
const secret = key.key_prefix + "-only-shown-at-creation";
const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  installBrowserStubs();
  saveAccessToken("session");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

function click(name: string) {
  fireEvent.click(screen.getByRole("button", { name }));
}

function open() {
  render(<AuthProvider><Settings open close={() => {}} user={user} /></AuthProvider>);
  expect(fetchMock).not.toHaveBeenCalled();
  click("API keys");
}

async function startCreation() {
  await screen.findByText("No API keys yet.");
  click("Create API key");
  fireEvent.change(screen.getByLabelText("API key name"), { target: { value: " Docs " } });
}

it("creates an expiring key, copies it on demand and leaves only its prefix after closing", async () => {
  fetchMock.mockResolvedValueOnce(Response.json([]))
    .mockResolvedValueOnce(Response.json({ api_key: key, secret }, { status: 201 }))
    .mockImplementation(async () => Response.json([key]));
  const writeText = vi.fn().mockRejectedValueOnce(new Error()).mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  open();
  await startCreation();
  const expires = screen.getByLabelText("Expires");
  fireEvent.change(expires, { target: { value: "2000-01-01T00:00" } });
  click("Create");
  expect(await screen.findByText("Choose a future expiration time.")).toBeTruthy();
  expect(fetchMock).toHaveBeenCalledTimes(1);
  const future = "2099-04-20T23:00";
  fireEvent.change(expires, { target: { value: future } });
  click("Create");
  const issued = within(await screen.findByRole("dialog", { name: "API key created" }));
  expect(issued.getByText(secret)).toBeTruthy();
  const [url, request] = fetchMock.mock.calls[1];
  expect(url).toBe(path);
  expect(request?.method).toBe("POST");
  expect(new Headers(request?.headers).get("Authorization")).toBe("Bearer session");
  expect(JSON.parse(String(request?.body))).toEqual({
    request_id: expect.stringMatching(/^[0-9a-f-]{36}$/), name: "Docs",
    expires_at: new Date(future).toISOString(), access_level: "agents",
  });
  expect(JSON.stringify([localStorage, sessionStorage])).not.toContain(secret);
  expect(writeText).not.toHaveBeenCalled();
  click("Copy");
  expect(await issued.findByRole("alert")).toBeTruthy();
  click("Copy");
  expect(await issued.findByText("API key copied")).toBeTruthy();
  expect(writeText).toHaveBeenLastCalledWith(secret);
  fireEvent.click(issued.getByRole("button", { name: "Close" }));
  expect(screen.queryByText(secret)).toBeNull();
  expect(await screen.findByText(key.key_prefix + "…")).toBeTruthy();
  click("Refresh");
  await screen.findByText("Docs");
  expect(screen.queryByText(secret)).toBeNull();
});

it("drops an open secret immediately when another tab changes the account", async () => {
  fetchMock.mockResolvedValueOnce(Response.json([]))
    .mockResolvedValueOnce(Response.json({ api_key: key, secret }, { status: 201 }))
    .mockResolvedValueOnce(Response.json([key]));
  open();
  await startCreation();
  click("Create");
  await screen.findByText(secret);
  saveAccessToken("other-session");
  fireEvent(window, new StorageEvent("storage"));
  expect(screen.queryByText(secret)).toBeNull();
  expect(screen.getByText("Your session changed. Reload before trying again.")).toBeTruthy();
});

it("reuses the request ID on failure and ignores a late secret after the session changes", async () => {
  let deliver!: (result: Response) => void;
  const pending = new Promise<Response>((resolve) => { deliver = resolve; });
  fetchMock.mockResolvedValueOnce(Response.json([]))
    .mockRejectedValueOnce(new Error("offline"))
    .mockReturnValueOnce(pending);
  open();
  await startCreation();
  fireEvent.change(screen.getByLabelText("Expires"), { target: { value: "" } });
  click("Create");
  await screen.findByRole("alert");
  click("Create");
  const requests = fetchMock.mock.calls.slice(1).map(([, init]) => JSON.parse(String(init?.body)));
  expect(requests).toHaveLength(2);
  expect(requests[1]).toEqual(requests[0]);
  expect(requests[0].expires_at).toBeNull();
  saveAccessToken("other-session");
  await act(async () => deliver(Response.json({ api_key: key, secret })));
  expect(screen.queryByText(secret)).toBeNull();
  expect(JSON.stringify([localStorage, sessionStorage])).not.toContain(secret);
});

it("retries loading, keeps failed toggles unchanged and requires confirmation before revocation", async () => {
  fetchMock.mockRejectedValueOnce(new Error())
    .mockResolvedValueOnce(Response.json([key]))
    .mockResolvedValueOnce(Response.json({}, { status: 403 }))
    .mockResolvedValueOnce(Response.json({ ...key, is_enabled: false }))
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(Response.json([]));
  open();
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  const toggle = await screen.findByRole("switch", { name: "Enable key Docs" });
  fireEvent.click(toggle);
  await screen.findByRole("alert");
  expect(toggle.getAttribute("aria-checked")).toBe("true");
  fireEvent.click(toggle);
  await waitFor(() => expect(toggle.getAttribute("aria-checked")).toBe("false"));
  expect(fetchMock.mock.calls[3]).toEqual([path + "/7", expect.objectContaining({
    method: "PATCH", body: JSON.stringify({ is_enabled: false }),
  })]);
  click("Revoke key Docs");
  click("Cancel");
  expect(fetchMock).toHaveBeenCalledTimes(4);
  click("Revoke key Docs");
  click("Revoke");
  expect(await screen.findByText("No API keys yet.")).toBeTruthy();
  expect(fetchMock.mock.calls[4]).toEqual([path + "/7", expect.objectContaining({ method: "DELETE" })]);
});

it("describes the two read-only scopes, saves the choice, and blocks edits to expired keys", async () => {
  const saved = { ...key, access_level: "knowledge" };
  const expired = { ...key, id: 8, name: "Old", expires_at: "2001-01-01T00:00:00Z" };
  fetchMock.mockResolvedValueOnce(Response.json([key, expired]))
    .mockResolvedValueOnce(Response.json(saved))
    .mockResolvedValueOnce(Response.json([saved, expired]));
  open();
  await screen.findByText("Expired");
  expect(screen.getByRole("button", { name: "Change access for Old" }).hasAttribute("disabled")).toBe(true);
  click("Change access for Docs");
  expect(screen.getByText("GET /api/v1/agents/")).toBeTruthy();
  fireEvent.click(screen.getByRole("combobox", { name: "Key access" }));
  const option = await screen.findByRole("option", { name: "Personal knowledge search" });
  expect(screen.getAllByRole("option")).toHaveLength(2);
  fireEvent.keyDown(option, { key: "Enter", code: "Enter" });
  await screen.findByText(/POST \/api\/v1\/knowledge\/tools\/query_kb/);
  click("Save changes");
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Change access" })).toBeNull());
  expect(await screen.findByText("Personal knowledge search")).toBeTruthy();
  expect(fetchMock.mock.calls[1]).toEqual([path + "/7", expect.objectContaining({
    method: "PATCH", body: JSON.stringify({ access_level: "knowledge" }),
  })]);
});
