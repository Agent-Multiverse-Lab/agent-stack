import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { getCooperationTree, type CooperationTree } from "@/api/cooperation";
import { useSessionNavigation } from "./useSessionNavigation";

vi.mock("@/api/cooperation", () => ({ getCooperationTree: vi.fn() }));
const getTree = vi.mocked(getCooperationTree);

function snapshot(root: string, ...ids: string[]): CooperationTree {
  return {
    root_thread_id: root,
    stopped: false,
    sessions: [root, ...ids].map((id) => ({
      thread_id: id, name: id, title: id, agent_id: "research", path: id === root ? "/root" : "/root/" + id,
      parent_thread_id: id === root ? null : root, turn_id: null, run_id: null, status: "idle",
      queue_paused: false, has_pending_input: false, waiting_for: null, pending_interaction: null,
    })),
  };
}

const main = snapshot("main", "research", "writer");
const other = snapshot("other", "check");

function renderPage(...entries: string[]) {
  return renderHook(() => {
    const { pathname, search, hash } = useLocation();
    const navigate = useNavigate();
    const tree = useSessionNavigation(decodeURIComponent(pathname.slice(3)), false);
    return { ...tree, path: pathname + search + hash, navigate };
  }, { wrapper: ({ children }) => <MemoryRouter initialEntries={entries}>{children}</MemoryRouter> });
}

beforeEach(() => {
  getTree.mockReset().mockImplementation(async (id) => {
    if (main.sessions.some((row) => row.thread_id === id)) return main;
    if (other.sessions.some((row) => row.thread_id === id)) return other;
    throw new Error("Session is unavailable");
  });
});
afterEach(cleanup);

it("restores a tab on refresh and follows tab selection, back, forward and closing", async () => {
  const { result } = renderPage("/c/main?lang=en&session_id=writer#activity");
  await waitFor(() => expect(result.current.opened.map((s) => s.thread_id)).toEqual(["writer"]));
  await act(async () => result.current.open("research"));
  expect(result.current.path).toBe("/c/main?lang=en&session_id=research#activity");
  expect(result.current.opened.map((s) => s.thread_id)).toEqual(["writer", "research"]);
  await act(async () => result.current.navigate(-1));
  expect(result.current.selected).toBe("writer");
  await act(async () => result.current.navigate(1));
  expect(result.current.selected).toBe("research");
  await act(async () => result.current.closeTab("writer"));
  expect(result.current.selected).toBe("research");
  await act(async () => result.current.closeTab("research"));
  expect(result.current.opened).toEqual([]);
  expect(result.current.path).toBe("/c/main?lang=en&session_id=main#activity");
  expect(result.current.visible).toBe(true);
  await act(async () => result.current.close());
  expect(result.current.path).toBe("/c/main?lang=en#activity");
  expect(result.current.visible).toBe(false);
  await act(async () => result.current.navigate(-1));
  expect(result.current.selected).toBe("main");
});

it("replaces a direct child link with the owning tree and child tab", async () => {
  const { result } = renderPage("/c/other", "/c/writer");
  await waitFor(() => expect(result.current.path).toBe("/c/main?session_id=writer"));
  await waitFor(() => expect(result.current.opened[0]?.thread_id).toBe("writer"));
  await act(async () => result.current.navigate(-1));
  expect(result.current.path).toBe("/c/other");
  expect(result.current.opened).toEqual([]);
});

it("rejects a URL pointing outside the root without requesting the foreign session", async () => {
  const { result } = renderPage("/c/main?session_id=check");
  await waitFor(() => expect(result.current.path).toBe("/c/main"));
  expect(result.current.error).toBe("Session is unavailable");
  expect(result.current.visible).toBe(false);
  expect(result.current.opened).toEqual([]);
  expect(getTree.mock.calls.every(([id]) => id === "main")).toBe(true);
});

it("removes a detached tab on refresh and never opens a stale target", async () => {
  const { result } = renderPage("/c/main?session_id=writer");
  await waitFor(() => expect(result.current.opened).toHaveLength(1));
  getTree.mockResolvedValue(snapshot("main"));
  await act(async () => result.current.refresh());
  expect(result.current.path).toBe("/c/main");
  expect(result.current.visible).toBe(false);
  expect(result.current.opened).toEqual([]);
  await act(async () => result.current.navigateToSession("writer"));
  expect(result.current.path).toBe("/c/main");
  expect(result.current.error).toBe("Session is unavailable");
});

it("resolves tool links across trees and returns to the original tab", async () => {
  const { result } = renderPage("/c/main?session_id=writer");
  await waitFor(() => expect(result.current.selected).toBe("writer"));
  await act(async () => result.current.navigateToSession("check"));
  expect(result.current.path).toBe("/c/other?session_id=check");
  expect(result.current.opened.map((s) => s.thread_id)).toEqual(["check"]);
  await act(async () => result.current.navigateToSession("other"));
  expect(result.current.path).toBe("/c/other");
  expect(result.current.visible).toBe(false);
  await act(async () => result.current.navigate(-2));
  expect(result.current.path).toBe("/c/main?session_id=writer");
  expect(result.current.opened.map((s) => s.thread_id)).toEqual(["writer"]);
});

it("keeps a working tab when a tool link fails and ignores late results after newer clicks", async () => {
  const { result } = renderPage("/c/main?session_id=writer");
  await waitFor(() => expect(result.current.selected).toBe("writer"));
  await act(async () => result.current.navigateToSession("forbidden"));
  expect(result.current.error).toBe("Session is unavailable");
  expect(result.current.selected).toBe("writer");
  let finish!: (tree: CooperationTree) => void;
  getTree.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  act(() => { void result.current.navigateToSession("check"); });
  const signal = getTree.mock.calls.at(-1)![1];
  await act(async () => result.current.navigateToSession("research"));
  expect(signal.aborted).toBe(true);
  await act(async () => finish(other));
  expect(result.current.path).toBe("/c/main?session_id=research");
  expect(result.current.error).toBe("");
});

it("does not let late route restoration override a more recent cross-tree click", async () => {
  let restore!: (tree: CooperationTree) => void;
  let jump!: (tree: CooperationTree) => void;
  getTree.mockImplementationOnce(() => new Promise((resolve) => { restore = resolve; }))
    .mockImplementationOnce(() => new Promise((resolve) => { jump = resolve; }));
  const { result } = renderPage("/c/main?session_id=detached");
  act(() => { void result.current.navigateToSession("check"); });
  await act(async () => restore(main));
  await act(async () => jump(other));
  expect(result.current.path).toBe("/c/other?session_id=check");
  expect(result.current.selected).toBe("check");
  expect(result.current.error).toBe("");
});

it("opens a tool's newly created session before the next polling interval", async () => {
  const { result } = renderPage("/c/main");
  await waitFor(() => expect(result.current.rootId).toBe("main"));
  getTree.mockResolvedValue(snapshot("main", "new"));
  await act(async () => result.current.navigateToSession("new"));
  expect(result.current.path).toBe("/c/main?session_id=new");
  expect(result.current.opened.map((s) => s.thread_id)).toEqual(["new"]);
});

it("cancels pending resolution on browser navigation and ignores its late error", async () => {
  const { result } = renderPage("/c/other", "/c/main");
  await waitFor(() => expect(result.current.rootId).toBe("main"));
  let fail!: (error: Error) => void;
  getTree.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject; }));
  act(() => { void result.current.navigateToSession("writer"); });
  await act(async () => result.current.navigate(-1));
  await act(async () => fail(new Error("stale")));
  expect(result.current.path).toBe("/c/other");
  expect(result.current.error).toBe("");
});
