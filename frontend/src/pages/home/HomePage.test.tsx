import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import App from "@/app/App";
import { AuthProvider } from "@/context/AuthContext";
import { ModelProvider } from "@/context/ModelContext";
import { installBrowserStubs } from "@/test/browserStubs";

const agents = ["Alpha", "Beta"].map((name) => ({
  id: name.toLowerCase(), name, description: "", enabled: true, internal_only: false,
}));
const directory = vi.fn(() => Response.json(agents));
const request = vi.fn(async (path: string, options: RequestInit) => {
  if (options.method !== "GET") throw new Error("Unexpected write");
  if (path === "/api/auth/me") return Response.json({ uid: "reader", email: "reader@example.test" });
  if (path === "/api/v1/agents/") return directory();
  if (path === "/api/models?category=chat") {
    return Response.json({ data: { deepseek: { provider_id: "deepseek", models: [{ model_id: "deepseek-flash" }] } } });
  }
  if (path.startsWith("/api/v1/agents/sessions")) return Response.json({ items: [], has_more: false });
  return Response.json([]);
});

function LocationProbe() {
  const { pathname, search, state } = useLocation();
  return <output data-testid="route">{JSON.stringify([pathname, search, state])}</output>;
}

function openHome() {
  render(
    <MemoryRouter initialEntries={["/home"]}>
      <LocationProbe />
      <AuthProvider>
        <ModelProvider><App /></ModelProvider>
      </AuthProvider>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  localStorage.setItem("au.access_token", "offline");
  installBrowserStubs();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  vi.stubGlobal("fetch", request);
});
afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.useRealTimers();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("requires login before reading the agent directory and preserves the return path", async () => {
  localStorage.clear();
  openHome();
  await screen.findByRole("heading", { name: "Welcome back" });
  const [path, , state] = JSON.parse(screen.getByTestId("route").textContent!);
  expect(path).toBe("/login");
  expect(state.from.pathname).toBe("/home");
  expect(directory).not.toHaveBeenCalled();
});

it("links to AM workspaces and hands off the chosen public agent and unsent draft only once", async () => {
  openHome();
  await screen.findByText("Alpha");
  expect(document.title).toBe("Home · AM");
  expect(screen.getByText("deepseek-flash")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Agent" }).getAttribute("href")).toBe("/agent");
  expect(screen.getByRole("link", { name: "Knowledge" }).getAttribute("href")).toBe("/knowledge");
  expect(screen.getByRole("link", { name: "Chat" }).getAttribute("href")).toBe("/");
  fireEvent.click(screen.getByRole("button", { name: "Select agent" }));
  fireEvent.click(screen.getByRole("menuitemradio", { name: "Beta" }));
  const editor = screen.getByRole("textbox", { name: "Question or task" });
  fireEvent.change(editor, { target: { value: "  整理资料\n保留来源  " } });
  fireEvent.keyDown(editor, { key: "Enter", shiftKey: true });
  fireEvent.keyDown(editor, { key: "Enter", isComposing: true });
  fireEvent.keyDown(editor, { key: "Enter", keyCode: 229 });
  expect(screen.getByTestId("route").textContent).toContain("/home");
  fireEvent.keyDown(editor, { key: "Enter" });
  await screen.findByDisplayValue("整理资料\n保留来源", { normalizer: (text) => text });
  expect(screen.getByTestId("route").textContent).toBe(JSON.stringify(["/", "", null]));
  await waitFor(() => expect(screen.getByRole("button", { name: "Select agent" }).title).toBe("Beta"));
  expect(request.mock.calls.every(([, options]) => options.method === "GET")).toBe(true);
  fireEvent.click(screen.getByRole("link", { name: "Home" }));
  fireEvent.click(await screen.findByRole("link", { name: "Chat" }));
  expect(await screen.findByRole("textbox", { name: "Message" })).toHaveProperty("value", "");
});

it("keeps the draft and workspace links usable when the directory fails or is empty", async () => {
  directory.mockReturnValueOnce(new Response(null, { status: 503 })).mockReturnValueOnce(Response.json([]));
  openHome();
  await screen.findByText("Could not load agents");
  const editor = screen.getByRole("textbox", { name: "Question or task" });
  fireEvent.change(editor, { target: { value: "Review" } });
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await screen.findByText("No agent is available for chat");
  expect(editor).toHaveProperty("value", "Review");
  expect(screen.getByRole("link", { name: "Agent" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Select agent" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Continue in chat" }));
  await screen.findByDisplayValue("Review");
});

it("rechecks the public directory when an agent becomes unavailable", async () => {
  directory.mockReturnValueOnce(Response.json(agents)).mockReturnValueOnce(Response.json([agents[1]]));
  openHome();
  await screen.findByText("Alpha");
  fireEvent.click(screen.getByRole("button", { name: "Continue in chat" }));
  await screen.findByRole("textbox", { name: "Message" });
  await waitFor(() => expect(screen.getByRole("button", { name: "Select agent" }).title).toBe("Beta"));
  expect(directory).toHaveBeenCalledTimes(2);
});

it("discards a draft when the session expires and another account signs in", async () => {
  directory.mockReturnValueOnce(new Response(null, { status: 503 }))
    .mockReturnValueOnce(new Response(null, { status: 401 }));
  openHome();
  await screen.findByText("Could not load agents");
  fireEvent.change(screen.getByRole("textbox", { name: "Question or task" }), { target: { value: "Private draft" } });
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await screen.findByRole("heading", { name: "Welcome back" });
  request.mockResolvedValueOnce(Response.json({
    access_token: "another-token", user: { uid: "another", email: "another@example.test" },
  }));
  fireEvent.change(screen.getByRole("textbox", { name: "Email" }), { target: { value: "another@example.test" } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "offline-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign In" }));
  expect(await screen.findByRole("textbox", { name: "Question or task" })).toHaveProperty("value", "");
});

it("rotates real agents only while idle and respects reduced motion and page visibility", async () => {
  const media = Object.assign(new EventTarget(), { matches: false });
  vi.mocked(window.matchMedia).mockImplementation((query) => query.includes("reduced-motion")
    ? media as unknown as MediaQueryList
    : { matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() } as unknown as MediaQueryList);
  openHome();
  await screen.findByText("Alpha");
  const editor = screen.getByRole("textbox", { name: "Question or task" });
  vi.useFakeTimers();
  const advance = () => act(() => { vi.advanceTimersByTime(5000); });
  fireEvent.focus(editor);
  advance();
  expect(screen.getByText("Alpha")).toBeTruthy();
  fireEvent.blur(editor);
  advance();
  expect(screen.getByText("Beta")).toBeTruthy();
  fireEvent.change(editor, { target: { value: "x" } });
  advance();
  expect(screen.getByText("Beta")).toBeTruthy();
  fireEvent.change(editor, { target: { value: "" } });
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  fireEvent(document, new Event("visibilitychange"));
  advance();
  expect(screen.getByText("Beta")).toBeTruthy();
  hidden.mockReturnValue(false);
  fireEvent(document, new Event("visibilitychange"));
  media.matches = true;
  act(() => { media.dispatchEvent(new Event("change")); });
  advance();
  expect(screen.getByText("Beta")).toBeTruthy();
  expect(document.querySelector("svg animate")).toBeNull();
  expect(window.matchMedia).toHaveBeenCalledWith("(prefers-reduced-motion: reduce)");
});
