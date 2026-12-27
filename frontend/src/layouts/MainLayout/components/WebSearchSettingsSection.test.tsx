import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { clearAccessToken, saveAccessToken } from "@/api/session";
import type { WebSettings } from "@/api/web-search";
import { installBrowserStubs } from "@/test/browserStubs";
import { Settings } from "./Settings";

const path = "/api/agent/settings/web-search";
const admin = { id: 1, uid: "admin", email: "admin@example.test", is_admin: true, is_active: true };
const initial: WebSettings = {
  search: { selected: null, effective: "tavily" },
  fetch: { selected: null, effective: "tavily" },
  providers: [
    { id: "tavily", name: "Tavily", source: "environment", environment: "TAVILY_API_KEY", supports_fetch: true },
    { id: "deepseek", name: "DeepSeek", source: "none", environment: "DEEPSEEK_API_KEY", supports_fetch: true },
    { id: "doubao", name: "Doubao Custom", source: "database", environment: "DOUBAO_SEARCH_API_KEY", supports_fetch: false },
  ],
};
const request = vi.fn<typeof fetch>();

beforeEach(() => {
  installBrowserStubs();
  saveAccessToken("test-access");
  vi.stubGlobal("fetch", request);
});

afterEach(() => {
  cleanup();
  clearAccessToken();
  vi.unstubAllGlobals();
  request.mockReset();
});

function open() {
  render(<Settings open initialSection="web-search" close={() => {}} user={admin} />);
}

it("hides the section from members and does not read the configuration", () => {
  render(<Settings open initialSection="web-search" close={() => {}} user={{ ...admin, is_admin: false }} />);
  expect(screen.queryByRole("button", { name: "Web search" })).toBeNull();
  expect(request).not.toHaveBeenCalled();
});

it("retries a failed read, filters providers and updates only the selected operation", async () => {
  request.mockResolvedValueOnce(Response.json({}, { status: 503 }))
    .mockResolvedValueOnce(Response.json(initial))
    .mockResolvedValueOnce(Response.json({ ...initial, search: { selected: "doubao", effective: "doubao" } }));
  open();
  fireEvent.click(await screen.findByText("Retry"));
  await screen.findByRole("region", { name: "Tavily" });
  expect(request.mock.calls[1][0]).toBe(path);
  expect(new Headers(request.mock.calls[1][1]?.headers).get("Authorization")).toBe("Bearer test-access");
  expect(screen.getByDisplayValue("Using TAVILY_API_KEY")).toBeTruthy();
  expect(screen.getByDisplayValue(/••••••••/)).toBeTruthy();
  const search = screen.getByRole("combobox", { name: "Search provider" });
  fireEvent.click(search);
  expect((await screen.findByRole("option", { name: "DeepSeek" })).getAttribute("aria-disabled")).toBe("true");
  fireEvent.keyDown(screen.getByRole("option", { name: "Doubao Custom" }), { key: "Enter", code: "Enter" });
  await waitFor(() => expect(within(search).getByText("Doubao Custom")).toBeTruthy());
  expect(request.mock.calls[2]).toMatchObject([path + "/defaults/search", {
    method: "PUT", body: JSON.stringify({ provider: "doubao" }),
  }]);
  const extraction = screen.getByRole("combobox", { name: "Page extraction provider" });
  expect(within(extraction).getByText("Automatic · Tavily")).toBeTruthy();
  fireEvent.click(extraction);
  await screen.findByRole("option", { name: "Tavily" });
  expect(screen.queryByRole("option", { name: "Doubao Custom" })).toBeNull();
});

it("tests both operations on a draft without saving, keeps failed edits and clears the draft after saving", async () => {
  const changed = structuredClone(initial);
  changed.providers[1].source = "database";
  request.mockResolvedValueOnce(Response.json(initial))
    .mockResolvedValueOnce(Response.json({ passed: true }))
    .mockResolvedValueOnce(Response.json({ detail: "Missing page content" }, { status: 502 }))
    .mockResolvedValueOnce(Response.json({}, { status: 500 }))
    .mockResolvedValueOnce(Response.json(changed));
  open();
  const card = () => within(screen.getByRole("region", { name: "DeepSeek" }));
  await screen.findByRole("region", { name: "DeepSeek" });
  expect(card().getByText("Test connection").hasAttribute("disabled")).toBe(true);
  fireEvent.click(card().getByText("Edit"));
  const input = card().getByLabelText("DeepSeek API key");
  expect(input.getAttribute("type")).toBe("password");
  fireEvent.change(input, { target: { value: " draft-credential " } });
  fireEvent.click(card().getByText("Test connection"));
  await card().findByText("Search · Passed");
  expect(card().getByText(/Page extraction · Failed · Missing page content/)).toBeTruthy();
  expect(request.mock.calls.slice(1).map(([url, options]) => [url, options?.method, JSON.parse(String(options?.body))]))
    .toEqual(["search", "fetch"].map((operation) => [path + "/test", "POST", {
      operation, provider: "deepseek", api_key: "draft-credential",
    }]));
  fireEvent.change(input, { target: { value: "replacement-secret" } });
  expect(card().queryByRole("status")).toBeNull();
  fireEvent.click(card().getByText("Save"));
  await screen.findByText("Unable to save web search settings.");
  expect(card().getByDisplayValue("replacement-secret")).toBeTruthy();
  fireEvent.click(card().getByText("Save"));
  await screen.findByText("Saved");
  expect(request.mock.calls[4]).toMatchObject([path + "/keys/deepseek", {
    method: "PUT", body: JSON.stringify({ api_key: "replacement-secret" }),
  }]);
  expect(document.body.innerHTML).not.toContain("replacement-secret");
  expect(card().getByDisplayValue(/Saved key/)).toBeTruthy();
  fireEvent.click(card().getByText("Edit"));
  expect(card().getByDisplayValue("")).toBeTruthy();
  fireEvent.click(card().getByText("Cancel"));
  expect(card().getByDisplayValue(/Saved key/)).toBeTruthy();
});

it("tests a saved search-only service without sending a key and confirms clearing it", async () => {
  const changed = structuredClone(initial);
  changed.providers[2].source = "none";
  request.mockResolvedValueOnce(Response.json(initial))
    .mockResolvedValueOnce(Response.json({ passed: true }))
    .mockResolvedValueOnce(Response.json(changed));
  open();
  const card = () => within(screen.getByRole("region", { name: "Doubao Custom" }));
  await screen.findByRole("region", { name: "Doubao Custom" });
  fireEvent.click(card().getByText("Test connection"));
  await card().findByText("Search · Passed");
  expect(request).toHaveBeenCalledTimes(2);
  expect(JSON.parse(String(request.mock.calls[1][1]?.body))).toEqual({ provider: "doubao", operation: "search" });
  fireEvent.click(card().getByText("Edit"));
  fireEvent.click(card().getByText("Clear saved key"));
  expect(request).toHaveBeenCalledTimes(2);
  fireEvent.click(card().getByText("Confirm removal"));
  await screen.findByText("Saved");
  expect(request.mock.calls[2][1]?.body).toBe(JSON.stringify({ api_key: "" }));
  expect(card().getByDisplayValue("Not configured")).toBeTruthy();
});
