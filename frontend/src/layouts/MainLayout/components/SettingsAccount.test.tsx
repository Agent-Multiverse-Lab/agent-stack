import { useEffect } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { getAccessToken, saveAccessToken } from "@/api/session";
import { AuthProvider, useAuth } from "@/context/AuthContext";
import { useAccountName } from "@/context/useAccountName";
import { installBrowserStubs } from "@/test/browserStubs";
import { Settings } from "./Settings";

const user = {
  id: 1, uid: "uid-one", email: "alice@example.com", is_active: true, is_admin: false, created_at: "2026-01-01T12:00:00Z",
};
const passwordPath = "/api/auth/me/password";
const activityPath = "/api/auth/me/message-activity";
const request = vi.fn<typeof fetch>();
const change = vi.fn<() => Promise<Response>>();

function Account() {
  const { user, restore } = useAuth();
  const { name } = useAccountName(user);
  useEffect(() => { void restore(); }, [restore]);
  if (!user) return null;
  return (
    <>
      <span data-testid="sidebar-name">{name}</span>
      <Settings open close={() => {}} initialSection="account" user={user} />
    </>
  );
}

async function openAccount() {
  render(<AuthProvider><Account /></AuthProvider>);
  await screen.findByText("No messages in the past year.");
}

function click(name: string) {
  fireEvent.click(screen.getByRole("button", { name }));
}

function fill(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

function enterPasswords(confirm = " new pass ") {
  fill("Current password", "old pass");
  fill("New password", " new pass ");
  fill("Confirm new password", confirm);
}

beforeEach(() => {
  installBrowserStubs();
  saveAccessToken("token");
  request.mockImplementation(async (url) => {
    if (url === "/api/auth/me") return Response.json(user);
    if (url === activityPath) return Response.json({ daily_message_counts: [] });
    if (url === passwordPath) return change();
    throw new Error("Unexpected API call");
  });
  vi.stubGlobal("fetch", request);
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it("refreshes account and activity, copies the exact UID and scopes editable names to this browser account", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  localStorage.setItem("am.display-name.uid-two", "Bob");
  await openAccount();
  expect(screen.getByText("Joined")).toBeTruthy();
  expect(screen.getByTestId("sidebar-name").textContent).toBe("alice");
  click("Copy ID");
  expect(writeText).toHaveBeenCalledWith("uid-one");
  click("Edit display name");
  fill("Display name", "x");
  expect(screen.getByRole("button", { name: "Save" }).hasAttribute("disabled")).toBe(true);
  fill("Display name", "  Alice A  ");
  click("Save");
  expect(screen.getByTestId("sidebar-name").textContent).toBe("Alice A");
  expect(localStorage.getItem("am.display-name.uid-two")).toBe("Bob");
  click("Edit display name");
  fill("Display name", "");
  click("Save");
  expect(screen.getByTestId("sidebar-name").textContent).toBe("alice");
  request.mockResolvedValueOnce(Response.json({ ...user, is_admin: true }));
  click("Refresh account");
  expect(await screen.findByText("Administrator")).toBeTruthy();
  expect(request.mock.calls.filter(([path]) => path === activityPath)).toHaveLength(2);
});

it("validates locally, never echoes server errors and drops password drafts on cancel and section change", async () => {
  await openAccount();
  click("Change password");
  enterPasswords("different");
  click("Save password");
  expect(screen.getByText("Passwords do not match")).toBeTruthy();
  fill("New password", "old pass");
  click("Save password");
  expect(screen.getByText("Choose a different password.")).toBeTruthy();
  fill("New password", "      ");
  click("Save password");
  expect(screen.getByText(/cannot be blank/)).toBeTruthy();
  expect(change).not.toHaveBeenCalled();
  click("Cancel");
  click("Change password");
  expect((screen.getByLabelText("Current password") as HTMLInputElement).value).toBe("");
  change.mockResolvedValueOnce(Response.json({ detail: "sensitive" }, { status: 400 }));
  enterPasswords();
  click("Save password");
  expect(await screen.findByText("Incorrect current password.")).toBeTruthy();
  expect(screen.queryByText("sensitive")).toBeNull();
  expect(getAccessToken()).toBe("token");
  expect((screen.getByLabelText("New password") as HTMLInputElement).value).toBe("");
  enterPasswords();
  click("General");
  click("Account");
  await screen.findByText("No messages in the past year.");
  expect(screen.queryByLabelText("New password")).toBeNull();
});

it("sends only the untrimmed original and new passwords and logs out on success", async () => {
  await openAccount();
  click("Change password");
  enterPasswords();
  change.mockResolvedValueOnce(new Response(null, { status: 204 }));
  click("Save password");
  await waitFor(() => expect(getAccessToken()).toBeNull());
  const [path, options] = request.mock.calls.at(-1)!;
  expect(path).toBe(passwordPath);
  expect(options?.method).toBe("POST");
  expect(new Headers(options?.headers).get("Authorization")).toBe("Bearer token");
  expect(JSON.parse(String(options?.body))).toEqual({ current_password: "old pass", new_password: " new pass " });
  expect(JSON.stringify(localStorage)).not.toContain("pass");
});

it.each([204, 401])("ignores a late %i and never submits a stale form with another token", async (status) => {
  await openAccount();
  click("Change password");
  enterPasswords();
  let finish!: (response: Response) => void;
  change.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  click("Save password");
  expect(screen.getByRole("button", { name: "Saving..." }).hasAttribute("disabled")).toBe(true);
  saveAccessToken("someone-else");
  await act(async () => finish(new Response(null, { status })));
  expect(getAccessToken()).toBe("someone-else");
  expect(screen.getByText(/Your session changed/)).toBeTruthy();
  enterPasswords();
  click("Save password");
  await screen.findByText(/Your session changed/);
  expect(change).toHaveBeenCalledTimes(1);
});
