import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { listThreads } from "@/api/thread";
import { cancelDockerCommand, deleteSandboxFile, downloadSandboxFile, listDockerInstances, rebuildDockerInstance, listSandboxWorkspace, readSandboxFile, renameSandboxFile, updateSandboxFile, uploadSandboxFile } from "@/api/sandbox";
import SandboxPage from "@/pages/sandbox/SandboxPage";
import { installBrowserStubs } from "@/test/browserStubs";

vi.mock("@/api/thread", () => ({ listThreads: vi.fn() }));
vi.mock("@/api/sandbox", () => ({
  cancelDockerCommand: vi.fn(),
  listDockerInstances: vi.fn(),
  rebuildDockerInstance: vi.fn(),
  listSandboxWorkspace: vi.fn(),
  readSandboxFile: vi.fn(),
  downloadSandboxFile: vi.fn(),
  renameSandboxFile: vi.fn(),
  deleteSandboxFile: vi.fn(),
  updateSandboxFile: vi.fn(),
  uploadSandboxFile: vi.fn(),
}));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(renameSandboxFile).mockResolvedValue({ path: "/workspace/renamed.md" });
  vi.mocked(deleteSandboxFile).mockResolvedValue(undefined);
  vi.mocked(updateSandboxFile).mockResolvedValue(undefined);
  vi.mocked(downloadSandboxFile).mockResolvedValue(new Blob(["png-bytes"], { type: "image/png" }));
  vi.mocked(uploadSandboxFile).mockResolvedValue({
    name: "new-doc.md",
    path: "/workspace/new-doc.md",
    kind: "file",
    size: 100,
    modified_at: "2026-09-21T00:00:00Z",
    file_type: "document",
  });
  installBrowserStubs();
  Object.defineProperty(Element.prototype, "getAnimations", { configurable: true, value: () => [] });
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(1000);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(700);
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({ x: 0, y: 0, top: 0, left: 0, right: 1000, bottom: 700, width: 1000, height: 700, toJSON: () => ({}) });
  vi.stubGlobal("ResizeObserver", class {
    constructor(private callback: ResizeObserverCallback) {}
    observe(target: Element) {
      this.callback([{ target, borderBoxSize: [{ inlineSize: 1000, blockSize: 700 }], contentBoxSize: [{ inlineSize: 1000, blockSize: 700 }], devicePixelContentBoxSize: [{ inlineSize: 1000, blockSize: 700 }], contentRect: target.getBoundingClientRect() }], this as unknown as ResizeObserver);
    }
    unobserve() {}
    disconnect() {}
  });
  vi.mocked(listThreads).mockResolvedValue({
    items: [{
      thread_id: "thread-1",
      title: "Sandbox session",
      project_id: null,
      pinned: false,
      pinned_at: null,
      agent_id: "leader",
      metadata: {},
      created_at: "2026-09-21T00:00:00Z",
      updated_at: "2026-09-21T00:00:00Z",
    }],
    next_cursor: null,
    has_more: false,
  });
  vi.mocked(listSandboxWorkspace).mockImplementation(async (_threadId, path = "/workspace") => ({
    thread_id: "thread-1",
    sandbox_id: "s2c-real",
    status: "running",
    path,
    entries: path === "/workspace/outputs"
      ? [
          { name: "analysis-report.md", path: "/workspace/outputs/analysis-report.md", kind: "file", size: 42, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
          { name: "scene-summary.json", path: "/workspace/outputs/scene-summary.json", kind: "file", size: 18, modified_at: "2026-09-21T00:00:00Z", file_type: "data" },
        ]
      : path === "/workspace/scripts" ? [
          { name: "tool.py", path: "/workspace/scripts/tool.py", kind: "file", size: 15, modified_at: "2026-09-21T00:00:00Z", file_type: "code" },
        ]
      : path === "/workspace/docs" ? [
          { name: "guide.md", path: "/workspace/docs/guide.md", kind: "file", size: 20, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
        ] : [
          { name: "outputs", path: "/workspace/outputs", kind: "directory", size: null, modified_at: "2026-09-21T00:00:00Z" },
          { name: "notes.txt", path: "/workspace/notes.txt", kind: "file", size: 8, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
          { name: "README.md", path: "/workspace/README.md", kind: "file", size: 10, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
          { name: "chart.png", path: "/workspace/chart.png", kind: "file", size: 2048, modified_at: "2026-09-21T00:00:00Z", file_type: "image" },
          { name: "scripts", path: "/workspace/scripts", kind: "directory", size: null, modified_at: "2026-09-21T00:00:00Z" },
          { name: "docs", path: "/workspace/docs", kind: "directory", size: null, modified_at: "2026-09-21T00:00:00Z" },
        ],
  }));
  vi.mocked(readSandboxFile).mockImplementation(async (_threadId, path) => ({
    thread_id: "thread-1",
    sandbox_id: "s2c-real",
    path,
    content: path.endsWith("README.md") ? "# Sandbox readme\n\nHello **world**." : "Notes content",
    encoding: "utf-8",
    truncated: false,
  }));
});

it("hides Docker runtime controls for other deployments", async () => {
  render(<SandboxPage />);
  await screen.findByText("notes.txt");
  expect(screen.queryByRole("button", { name: "Docker instances" })).toBeNull();
  expect(listDockerInstances).not.toHaveBeenCalled();
});

it("only rebuilds an idle instance after confirmation and refreshes the result", async () => {
  vi.mocked(listSandboxWorkspace).mockResolvedValueOnce({
    docker_runtime_enabled: true, thread_id: "thread-1", sandbox_id: "logical", status: "running", path: "/workspace", entries: [],
  });
  const idle = { generation: "instance", thread_id: "t", run_id: "r", status: "idle", command_id: null, deadline: null } as const;
  vi.mocked(listDockerInstances).mockResolvedValueOnce([
    idle, { ...idle, generation: "other", status: "running", command_id: "busy" },
  ]).mockResolvedValue([{ ...idle, status: "releasing" }]);
  vi.mocked(rebuildDockerInstance).mockResolvedValue({ status: "releasing" });
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "Docker instances" }));
  expect(await screen.findByText("Command running")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Rebuild" }));
  expect(rebuildDockerInstance).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Confirm rebuild" }));
  expect(rebuildDockerInstance).toHaveBeenCalledWith("instance");
  expect(await screen.findByText("Releasing container")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Rebuild" })).toBeNull();
});

const firstCommand = { command_id: "first", deadline: "2026-09-21T12:00:00Z", cancel_requested: false };
const secondCommand = { ...firstCommand, command_id: "second" };
const activeInstance = {
  generation: "generation", run_id: "run", thread_id: "thread-1", status: "running" as const,
  command_id: firstCommand.command_id, deadline: firstCommand.deadline, commands: [firstCommand, secondCommand],
};

async function openDockerInstances() {
  vi.mocked(listSandboxWorkspace).mockResolvedValueOnce({
    docker_runtime_enabled: true, thread_id: "thread-1", sandbox_id: "logical", status: "running", path: "/workspace", entries: [],
  });
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "Docker instances" }));
  await screen.findByText("Command running");
}

it("cancels only the selected command and blocks rebuild until the last command exits", async () => {
  vi.mocked(listDockerInstances).mockResolvedValue([activeInstance]);
  vi.mocked(cancelDockerCommand).mockResolvedValue({ status: "cancelling" });
  await openDockerInstances();
  expect(screen.getAllByRole("button", { name: /^Cancel command / })).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "Cancel command second" }));
  expect(cancelDockerCommand).toHaveBeenCalledExactlyOnceWith("generation", "second");
  await waitFor(() => expect(listDockerInstances).toHaveBeenCalledTimes(2));
  expect(screen.getByRole("button", { name: "Cancelling second" }).hasAttribute("disabled")).toBe(true);
  expect(screen.getByRole("button", { name: "Cancel command first" }).hasAttribute("disabled")).toBe(false);

  const refresh = screen.getByRole("button", { name: "Refresh instances" });
  vi.mocked(listDockerInstances).mockResolvedValue([{
    ...activeInstance, command_id: "second", commands: [{ ...secondCommand, cancel_requested: true }],
  }]);
  fireEvent.click(refresh);
  await waitFor(() => expect(screen.queryByText("first")).toBeNull());
  expect(screen.queryByRole("button", { name: "Rebuild" })).toBeNull();
  vi.mocked(listDockerInstances).mockResolvedValue([{
    ...activeInstance, status: "idle", command_id: null, deadline: null, commands: [],
  }]);
  fireEvent.click(refresh);
  expect(await screen.findByRole("button", { name: "Rebuild" })).toBeTruthy();
  expect(screen.queryByText("second")).toBeNull();
});

it("respects remote cancellation and refreshes after a failed request without affecting other commands", async () => {
  vi.mocked(listDockerInstances).mockResolvedValue([{
    ...activeInstance, commands: [{ ...firstCommand, cancel_requested: true }, secondCommand],
  }]);
  vi.mocked(cancelDockerCommand).mockRejectedValueOnce(new Error("request failed")).mockResolvedValue({ status: "cancelling" });
  await openDockerInstances();
  expect(screen.getByRole("button", { name: "Cancelling first" }).hasAttribute("disabled")).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Cancel command second" }));
  expect(await screen.findByText("Could not cancel the command. Refresh and try again.")).toBeTruthy();
  expect(listDockerInstances).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByRole("button", { name: "Cancel command second" }));
  expect(await screen.findByRole("button", { name: "Cancelling second" })).toBeTruthy();
  expect(screen.queryByText("Could not cancel the command. Refresh and try again.")).toBeNull();
  expect(cancelDockerCommand).toHaveBeenCalledTimes(2);
});

it("opens a workspace folder from the real sandbox response and hides outputs in workspace", async () => {
  render(<SandboxPage />);
  await screen.findByText("README.md");
  expect(screen.queryByRole("button", { name: "outputs" })).toBeNull();
  expect(screen.queryByText("outputs")).toBeNull();

  const scripts = await screen.findAllByRole("button", { name: "scripts" });
  fireEvent.click(scripts.at(-1)!);
  expect(await screen.findByText("tool.py")).toBeTruthy();
  expect(listSandboxWorkspace).toHaveBeenCalledWith("thread-1", "/workspace/scripts");
});

it("uploads a document from the left sidebar", async () => {
  render(<SandboxPage />);
  await screen.findByText("README.md");
  const uploadButton = screen.getByRole("button", { name: /Add document|添加文档/ });
  expect(uploadButton).toBeTruthy();

  const fileInput = screen.getByLabelText(/Add document|添加文档/) as HTMLInputElement;
  const file = new File(["test file content"], "uploaded.txt", { type: "text/plain" });
  fireEvent.change(fileInput, { target: { files: [file] } });

  await waitFor(() => {
    expect(uploadSandboxFile).toHaveBeenCalledWith("thread-1", "/workspace", file);
  });
});

it("filters the flat file list", async () => {
  render(<SandboxPage />);
  await screen.findByText("README.md");
  expect(screen.getByRole("heading", { name: "Workspace" })).toBeTruthy();
  expect(screen.queryByRole("combobox", { name: "Session" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Filter this folder" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Filter this folder" }), { target: { value: "readme" } });
  const files = within(screen.getByRole("list", { name: "Workspace files" }));
  expect(files.getByText("README.md")).toBeTruthy();
  expect(files.queryByText("scripts")).toBeNull();
  expect(files.queryByText("notes.txt")).toBeNull();
});

it("switches files inside the same non-modal drawer and closes it", async () => {
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  expect(await screen.findByRole("heading", { name: "Sandbox readme" })).toBeTruthy();
  const drawer = screen.getByRole("dialog", { name: "README.md" });
  expect(drawer.getAttribute("aria-modal")).not.toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "notes.txt" }));
  expect(await screen.findByText("Notes content")).toBeTruthy();
  expect(screen.getByRole("dialog", { name: "notes.txt" })).toBe(drawer);
  fireEvent.click(screen.getByRole("button", { name: "Close preview" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByRole("list", { name: "Workspace files" })).toBeTruthy();
});

it("previews markdown and its source", async () => {
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  expect(await screen.findByRole("heading", { name: "Sandbox readme" })).toBeTruthy();
  expect(readSandboxFile).toHaveBeenCalledWith("thread-1", "/workspace/README.md");
  fireEvent.click(screen.getByRole("tab", { name: "Source code" }));
  await waitFor(() => expect(document.querySelector("pre code")?.textContent).toBe("# Sandbox readme\n\nHello **world**."));
});

it("does not replace a newer preview with a late file response", async () => {
  let finish!: (value: Awaited<ReturnType<typeof readSandboxFile>>) => void;
  vi.mocked(readSandboxFile).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await waitFor(() => expect(readSandboxFile).toHaveBeenCalledWith("thread-1", "/workspace/README.md"));
  fireEvent.click(screen.getByRole("button", { name: "notes.txt" }));
  expect(await screen.findByText("Notes content")).toBeTruthy();
  await act(async () => finish({ thread_id: "thread-1", sandbox_id: "sandbox", path: "/workspace/README.md", content: "Stale content", encoding: "utf-8", truncated: false }));
  expect(screen.queryByText("Stale content")).toBeNull();
  expect(screen.getByText("Notes content")).toBeTruthy();
});

it("ignores a late directory response after navigating elsewhere", async () => {
  let finish!: (value: Awaited<ReturnType<typeof listSandboxWorkspace>>) => void;
  render(<SandboxPage />);
  await screen.findByText("README.md");
  vi.mocked(listSandboxWorkspace).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  fireEvent.click(screen.getAllByRole("button", { name: "docs" })[0]);
  await waitFor(() => expect(listSandboxWorkspace).toHaveBeenCalledWith("thread-1", "/workspace/docs"));
  fireEvent.click(screen.getByRole("button", { name: "scripts" }));
  await waitFor(() => expect(listSandboxWorkspace).toHaveBeenCalledWith("thread-1", "/workspace/scripts"));
  await screen.findByText("tool.py");
  await act(async () => finish({ thread_id: "thread-1", sandbox_id: "sandbox", status: "running", path: "/workspace/docs", entries: [{ name: "late.txt", path: "/workspace/docs/late.txt", kind: "file", size: 4, modified_at: "" }] }));
  expect(screen.queryByText("late.txt")).toBeNull();
});

it("retries a directory error using refresh", async () => {
  vi.mocked(listSandboxWorkspace).mockRejectedValueOnce(new Error("Sandbox unavailable"));
  render(<SandboxPage />);
  expect(await screen.findByRole("alert")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Refresh workspace" }));
  expect(await screen.findByText("README.md")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("shows a file read error inside the drawer", async () => {
  vi.mocked(readSandboxFile).mockRejectedValueOnce(new Error("Binary preview is unavailable"));
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  expect(await screen.findByText("Binary preview is unavailable")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Close preview" })).toBeTruthy();
});

it("does not request a sandbox without a session", async () => {
  vi.mocked(listThreads).mockResolvedValue({ items: [], next_cursor: null, has_more: false });
  render(<SandboxPage />);
  expect(await screen.findByText("No sessions")).toBeTruthy();
  expect(listSandboxWorkspace).not.toHaveBeenCalled();
});

it("resizes the preview with the shadcn keyboard handle", async () => {
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await screen.findByRole("heading", { name: "Sandbox readme" });
  const handle = screen.getByRole("separator", { name: "Resize preview" });
  const before = handle.getAttribute("aria-valuenow");
  expect(before).not.toBeNull();
  fireEvent.keyDown(handle, { key: "ArrowLeft" });
  await waitFor(() => expect(handle.getAttribute("aria-valuenow")).not.toBe(before));
});

it("expands the preview across the file area and restores or closes it", async () => {
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await screen.findByRole("heading", { name: "Sandbox readme" });
  const files = document.getElementById("sandbox-files")!;
  const preview = document.getElementById("sandbox-preview")!;

  fireEvent.click(screen.getByRole("button", { name: "Expand preview" }));
  await waitFor(() => expect(files.style.flexGrow).toBe("0"));
  expect(preview.style.flexGrow).toBe("100");

  fireEvent.click(screen.getByRole("button", { name: "Restore preview width" }));
  await waitFor(() => expect(Number(files.style.flexGrow)).toBeGreaterThan(0));
  expect(Number(preview.style.flexGrow)).toBeGreaterThan(0);

  fireEvent.click(screen.getByRole("button", { name: "Close preview" }));
  await waitFor(() => expect(preview.style.flexGrow).toBe("0"));
});

it("opens file actions without opening the preview or offering folder deletion", async () => {
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "File actions: README.md" }));
  expect(await screen.findByRole("menuitem", { name: "Rename" })).toBeTruthy();
  expect(screen.getByRole("menuitem", { name: "Edit content" })).toBeTruthy();
  expect(screen.getByRole("menuitem", { name: "Delete" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "File actions: outputs" })).toBeNull();
  expect(readSandboxFile).not.toHaveBeenCalled();
});

it("renames a file and updates its open preview", async () => {
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await screen.findByRole("heading", { name: "Sandbox readme" });
  fireEvent.click(screen.getByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Rename" }));
  const dialog = screen.getByRole("dialog", { name: "Rename file" });
  fireEvent.change(within(dialog).getByRole("textbox", { name: "File name" }), { target: { value: "renamed.md" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
  await waitFor(() => expect(renameSandboxFile).toHaveBeenCalledWith("thread-1", "/workspace/README.md", "renamed.md"));
  expect(await screen.findByRole("dialog", { name: "renamed.md" })).toBeTruthy();
  await waitFor(() => expect(listSandboxWorkspace).toHaveBeenCalledTimes(2));
  expect(readSandboxFile).toHaveBeenCalledWith("thread-1", "/workspace/renamed.md");
});

it("requires deletion confirmation, retains errors, and closes the deleted preview", async () => {
  vi.mocked(deleteSandboxFile).mockRejectedValueOnce(new Error("File not found"));
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await screen.findByRole("heading", { name: "Sandbox readme" });
  const preview = screen.getByRole("dialog", { name: "README.md" });
  fireEvent.click(screen.getByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Delete" }));
  expect(deleteSandboxFile).not.toHaveBeenCalled();
  const dialog = screen.getByRole("dialog", { name: "Delete file" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
  expect(await within(dialog).findByRole("alert")).toHaveProperty("textContent", "File not found");
  expect(preview.isConnected).toBe(true);
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(deleteSandboxFile).toHaveBeenLastCalledWith("thread-1", "/workspace/README.md");
  await waitFor(() => expect(listSandboxWorkspace).toHaveBeenCalledTimes(2));
});

it("loads complete editor content and saves with the original version", async () => {
  let content = "First line\r\n";
  vi.mocked(readSandboxFile).mockImplementation(async (_threadId, path) => ({
    thread_id: "thread-1", sandbox_id: "s2c-real", path, content, encoding: "utf-8", truncated: false,
  }));
  vi.mocked(updateSandboxFile).mockImplementation(async (_threadId, _path, draft) => { content = draft; });
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  const editor = await screen.findByRole("textbox", { name: "File content" });
  expect(readSandboxFile).toHaveBeenCalledWith("thread-1", "/workspace/README.md", true);
  expect(editor).toHaveProperty("value", "First line\n");
  fireEvent.change(editor, { target: { value: "Second line\n" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(updateSandboxFile).toHaveBeenCalledWith("thread-1", "/workspace/README.md", "Second line\n", "First line\r\n"));
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "File content" })).toBeNull());
  expect(await screen.findByText("Second line")).toBeTruthy();
});

it("retains the draft on a save conflict", async () => {
  vi.mocked(updateSandboxFile).mockRejectedValueOnce(new Error("File changed. Reopen it before saving"));
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "File actions: notes.txt" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  fireEvent.change(await screen.findByRole("textbox", { name: "File content" }), { target: { value: "New draft" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "File changed. Reopen it before saving");
  expect(screen.getByRole("textbox", { name: "File content" })).toHaveProperty("value", "New draft");
});

it("cannot save a truncated editor response", async () => {
  vi.mocked(readSandboxFile).mockResolvedValue({
    thread_id: "thread-1", sandbox_id: "s2c-real", path: "/workspace/README.md",
    content: "Partial content", encoding: "utf-8", truncated: true,
  });
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "This file is too large to edit");
  expect(screen.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
  expect(updateSandboxFile).not.toHaveBeenCalled();
});

it("does not discard a different file's editor when a previous save finishes", async () => {
  let finish!: () => void;
  vi.mocked(updateSandboxFile).mockImplementationOnce(() => new Promise<void>((resolve) => { finish = resolve; }));
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "File actions: notes.txt" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  fireEvent.change(await screen.findByRole("textbox", { name: "File content" }), { target: { value: "Saved notes" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(updateSandboxFile).toHaveBeenCalled());
  fireEvent.click(screen.getByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  await waitFor(() => expect(screen.getByRole("textbox", { name: "File content" })).toHaveProperty("value", "# Sandbox readme\n\nHello **world**."));
  await act(async () => finish());
  expect(screen.getByRole("textbox", { name: "File content" })).toHaveProperty("value", "# Sandbox readme\n\nHello **world**.");
});

it("previews an image file without requesting UTF-8 text or offering text editing", async () => {
  render(<SandboxPage />);
  fireEvent.click(await screen.findByRole("button", { name: "chart.png" }));

  const image = await screen.findByRole("img", { name: "chart.png" });
  expect(image.getAttribute("src")).toBe("blob:sandbox-preview");
  expect(downloadSandboxFile).toHaveBeenCalledWith("thread-1", "/workspace/chart.png");
  expect(readSandboxFile).not.toHaveBeenCalled();

  const dialog = screen.getByRole("dialog", { name: "chart.png" });
  expect(within(dialog).queryByRole("button", { name: "Edit content" })).toBeNull();
  expect(within(dialog).queryByRole("button", { name: "Zoom in" })).toBeNull();
  expect(within(dialog).queryByRole("button", { name: "Rotate image" })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "File actions: chart.png" }));
  expect(await screen.findByRole("menuitem", { name: "Rename" })).toBeTruthy();
  expect(screen.queryByRole("menuitem", { name: "Edit content" })).toBeNull();
});
