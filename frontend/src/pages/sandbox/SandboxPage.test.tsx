import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { MemoryRouter } from "react-router";
import { searchMentionFiles } from "@/api/mention-search";
import i18n from "@/i18n";
import { listThreads } from "@/api/thread";
import { cancelDockerCommand, createWorkspaceDirectory, deleteWorkspaceDirectory, deleteSandboxFile, downloadSandboxFile, listDockerInstances, rebuildDockerInstance, listSandboxWorkspace, readSandboxFile, renameSandboxFile, updateSandboxFile, uploadSandboxFile } from "@/api/sandbox";
import { isImagePath } from "@/components/common/file-content-viewer";
import SandboxPage from "@/pages/sandbox/SandboxPage";
import { installBrowserStubs } from "@/test/browserStubs";

vi.mock("@/api/mention-search", () => ({ searchMentionFiles: vi.fn() }));
vi.mock("@/api/thread", () => ({ listThreads: vi.fn() }));
vi.mock("@/api/sandbox", () => ({
  cancelDockerCommand: vi.fn(),
  createWorkspaceDirectory: vi.fn(),
  deleteWorkspaceDirectory: vi.fn(),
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

function renderPage(route = "/sandbox") {
  return render(<MemoryRouter initialEntries={[route]}><SandboxPage /></MemoryRouter>);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(deleteWorkspaceDirectory).mockResolvedValue(undefined);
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
  vi.mocked(listSandboxWorkspace).mockImplementation(async (_threadId, path = "/workspace") => ({
    thread_id: "@personal",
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
          { name: "nested", path: "/workspace/docs/nested", kind: "directory", size: null, modified_at: "2026-09-21T00:00:00Z" },
        ]
      : path === "/workspace/docs/nested" ? [
          { name: "deep.txt", path: "/workspace/docs/nested/deep.txt", kind: "file", size: 12, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
        ] : [
          { name: "outputs", path: "/workspace/outputs", kind: "directory", size: null, modified_at: "2026-09-21T00:00:00Z" },
          { name: "notes.txt", path: "/workspace/notes.txt", kind: "file", size: 8, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
          { name: "README.md", path: "/workspace/README.md", kind: "file", size: 10, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
          { name: "chart.png", path: "/workspace/chart.png", kind: "file", size: 2048, modified_at: "2026-09-21T00:00:00Z", file_type: "image" },
          { name: "report.pdf", path: "/workspace/report.pdf", kind: "file", size: 4096, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
          { name: "scripts", path: "/workspace/scripts", kind: "directory", size: null, modified_at: "2026-09-21T00:00:00Z" },
          { name: "docs", path: "/workspace/docs", kind: "directory", size: null, modified_at: "2026-09-21T00:00:00Z" },
        ],
  }));
  vi.mocked(readSandboxFile).mockImplementation(async (_threadId, path) => ({
    thread_id: "@personal",
    sandbox_id: "s2c-real",
    path,
    content: path.endsWith("README.md") ? "# Sandbox readme\n\nHello **world**." : "Notes content",
    encoding: "utf-8",
    truncated: false,
  }));
});

it("hides Docker runtime controls for other deployments", async () => {
  renderPage();
  await screen.findByText("notes.txt");
  expect(screen.queryByRole("button", { name: "Docker instances" })).toBeNull();
  expect(listDockerInstances).not.toHaveBeenCalled();
});

it("only rebuilds an idle instance after confirmation and refreshes the result", async () => {
  vi.mocked(listSandboxWorkspace).mockResolvedValueOnce({
    docker_runtime_enabled: true, thread_id: "@personal", sandbox_id: "logical", status: "running", path: "/workspace", entries: [],
  });
  const idle = { generation: "instance", thread_id: "t", run_id: "r", status: "idle", command_id: null, deadline: null } as const;
  vi.mocked(listDockerInstances).mockResolvedValueOnce([
    idle, { ...idle, generation: "other", status: "running", command_id: "busy" },
  ]).mockResolvedValue([{ ...idle, status: "releasing" }]);
  vi.mocked(rebuildDockerInstance).mockResolvedValue({ status: "releasing" });
  renderPage();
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
  generation: "generation", run_id: "run", thread_id: "@personal", status: "running" as const,
  command_id: firstCommand.command_id, deadline: firstCommand.deadline, commands: [firstCommand, secondCommand],
};

async function openDockerInstances() {
  vi.mocked(listSandboxWorkspace).mockResolvedValueOnce({
    docker_runtime_enabled: true, thread_id: "@personal", sandbox_id: "logical", status: "running", path: "/workspace", entries: [],
  });
  renderPage();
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
  expect(await screen.findByText("request failed")).toBeTruthy();
  await waitFor(() => expect(listDockerInstances).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByRole("button", { name: "Cancel command second" }));
  expect(await screen.findByRole("button", { name: "Cancelling second" })).toBeTruthy();
  expect(screen.queryByText("request failed")).toBeNull();
  expect(cancelDockerCommand).toHaveBeenCalledTimes(2);
});

it("browses personal folders and keeps the reserved outputs folder accessible", async () => {
  renderPage();
  await screen.findByText("README.md");
  expect(screen.getAllByRole("button", { name: "outputs" }).length).toBeGreaterThan(0);
  expect(screen.queryByRole("button", { name: "File actions: outputs" })).toBeNull();

  const scripts = await screen.findAllByRole("button", { name: "scripts" });
  fireEvent.click(scripts.at(-1)!);
  expect(await screen.findByText("tool.py")).toBeTruthy();
  expect(listThreads).not.toHaveBeenCalled();
  expect(listSandboxWorkspace).toHaveBeenCalledWith("@personal", "/workspace/scripts", expect.any(AbortSignal));
});

it("uploads a document from the left sidebar", async () => {
  renderPage();
  await screen.findByText("README.md");
  const sidebar = screen.getByRole("complementary", { name: "Workspace sidebar" });
  const uploadButton = within(sidebar).getByRole("button", { name: "Upload files" });

  const fileInput = screen.getByLabelText(/Add document|添加文档/) as HTMLInputElement;
  const picker = vi.spyOn(fileInput, "click");
  fireEvent.click(uploadButton);
  expect(picker).toHaveBeenCalledOnce();
  const file = new File(["test file content"], "uploaded.txt", { type: "text/plain" });
  fireEvent.change(fileInput, { target: { files: [file] } });

  await waitFor(() => {
    expect(uploadSandboxFile).toHaveBeenCalledWith("@personal", "/workspace", file, "uploaded.txt");
  });
});

it("keeps uploads and file actions available when the folder navigator is collapsed", async () => {
  renderPage();
  await screen.findByText("README.md");
  const toggle = screen.getByRole("button", { name: "Collapse sidebar" });
  fireEvent.click(toggle);
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByRole("navigation", { name: "Workspace folders" })).toBeNull();
  const table = screen.getByRole("table", { name: "Workspace files" });
  expect(within(table).getAllByRole("columnheader").map((header) => header.textContent))
    .toEqual(["Name", "Size", "Updated", "Actions"]);
  expect(within(table).getByRole("button", { name: "File actions: README.md" })).toBeTruthy();
  const picker = vi.spyOn(screen.getByLabelText("Add document"), "click");
  fireEvent.click(screen.getByRole("button", { name: "Upload files" }));
  expect(picker).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button", { name: "Expand sidebar" }));
  expect(screen.getByRole("navigation", { name: "Workspace folders" })).toBeTruthy();
});

it("uses a separate preview on narrow screens and allows returning to the same folder", async () => {
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 390, 720));
  renderPage();
  await screen.findByText("README.md");
  fireEvent.click(screen.getByRole("button", { name: "Expand sidebar" }));
  const nav = screen.getByRole("navigation", { name: "Workspace folders" });
  fireEvent.click(within(nav).getByRole("button", { name: "docs" }));
  fireEvent.click(await screen.findByRole("button", { name: "guide.md" }));
  const preview = await screen.findByRole("dialog", { name: "guide.md" });
  expect(document.getElementById("sandbox-preview")!.contains(preview)).toBe(false);
  fireEvent.click(within(preview).getByRole("button", { name: "Close preview" }));
  expect(await screen.findByRole("button", { name: "guide.md" })).toBeTruthy();
});

it("filters the file table and restores focus when Escape clears the search", async () => {
  renderPage();
  await screen.findByText("README.md");
  expect(screen.getByRole("heading", { name: "Workspace", level: 1 })).toBeTruthy();
  expect(screen.queryByRole("main")).toBeNull();
  expect(screen.queryByRole("combobox", { name: "Session" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Filter this folder" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Filter this folder" }), { target: { value: "readme" } });
  const files = within(screen.getByRole("table", { name: "Workspace files" }));
  expect(files.getByText("README.md")).toBeTruthy();
  expect(files.queryByText("scripts")).toBeNull();
  expect(screen.getByText("1 item")).toBeTruthy();
  expect(files.queryByText("notes.txt")).toBeNull();
  fireEvent.keyDown(screen.getByRole("textbox", { name: "Filter this folder" }), { key: "Escape" });
  expect(files.getByText("notes.txt")).toBeTruthy();
  expect(screen.getByText("7 items")).toBeTruthy();
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "Filter this folder" }));
});

it("switches files inside the same non-modal drawer and closes it", async () => {
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  expect(await screen.findByRole("heading", { name: "Sandbox readme" })).toBeTruthy();
  const drawer = screen.getByRole("dialog", { name: "README.md" });
  expect(drawer.getAttribute("aria-modal")).not.toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "notes.txt" }));
  expect(await screen.findByText("Notes content")).toBeTruthy();
  expect(screen.getByRole("dialog", { name: "notes.txt" })).toBe(drawer);
  fireEvent.click(screen.getByRole("button", { name: "Close preview" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByRole("table", { name: "Workspace files" })).toBeTruthy();
});

it("previews markdown and its source", async () => {
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  expect(await screen.findByRole("heading", { name: "Sandbox readme" })).toBeTruthy();
  expect(readSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/README.md", false, expect.any(AbortSignal));
  fireEvent.click(screen.getByRole("tab", { name: "Source code" }));
  await waitFor(() => expect(document.querySelector("pre code")?.textContent).toBe("# Sandbox readme\n\nHello **world**."));
});

it("does not replace a newer preview with a late file response", async () => {
  let finish!: (value: Awaited<ReturnType<typeof readSandboxFile>>) => void;
  vi.mocked(readSandboxFile).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await waitFor(() => expect(readSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/README.md", false, expect.any(AbortSignal)));
  fireEvent.click(screen.getByRole("button", { name: "notes.txt" }));
  expect(await screen.findByText("Notes content")).toBeTruthy();
  await act(async () => finish({ thread_id: "@personal", sandbox_id: "sandbox", path: "/workspace/README.md", content: "Stale content", encoding: "utf-8", truncated: false }));
  expect(screen.queryByText("Stale content")).toBeNull();
  expect(screen.getByText("Notes content")).toBeTruthy();
});

it("ignores a late directory response after navigating elsewhere and aborts the previous signal", async () => {
  let finish!: (value: Awaited<ReturnType<typeof listSandboxWorkspace>>) => void;
  let docsSignal: AbortSignal | undefined;
  renderPage();
  await screen.findByText("README.md");
  vi.mocked(listSandboxWorkspace).mockImplementationOnce((_t, _p, signal) => {
    docsSignal = signal;
    return new Promise((resolve) => { finish = resolve; });
  });
  fireEvent.click(screen.getAllByRole("button", { name: "docs" })[0]);
  await waitFor(() => expect(listSandboxWorkspace).toHaveBeenCalledWith("@personal", "/workspace/docs", expect.any(AbortSignal)));
  fireEvent.click(screen.getByRole("button", { name: "scripts" }));
  await waitFor(() => expect(listSandboxWorkspace).toHaveBeenCalledWith("@personal", "/workspace/scripts", expect.any(AbortSignal)));
  expect(docsSignal?.aborted).toBe(true);
  await screen.findByText("tool.py");
  await act(async () => finish({ thread_id: "@personal", sandbox_id: "sandbox", status: "running", path: "/workspace/docs", entries: [{ name: "late.txt", path: "/workspace/docs/late.txt", kind: "file", size: 4, modified_at: "" }] }));
  expect(screen.queryByText("late.txt")).toBeNull();
});

it("retries a directory error using the explicit Retry button", async () => {
  vi.mocked(listSandboxWorkspace).mockRejectedValueOnce(new Error("Sandbox unavailable"));
  renderPage();
  const alert = await screen.findByRole("alert");
  fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("README.md")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("shows a file read error inside the drawer", async () => {
  vi.mocked(readSandboxFile).mockRejectedValueOnce(new Error("Binary preview is unavailable"));
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  expect(await screen.findByText("Binary preview is unavailable")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Close preview" })).toBeTruthy();
});

it("opens the personal workspace without a session", async () => {
  vi.mocked(listThreads).mockResolvedValue({ items: [], next_cursor: null, has_more: false });
  renderPage();
  expect(await screen.findByText("README.md")).toBeTruthy();
  expect(listSandboxWorkspace).toHaveBeenCalledWith("@personal", "/workspace", expect.any(AbortSignal));
  expect(listThreads).not.toHaveBeenCalled();
});

it("resizes the preview with the shadcn keyboard handle", async () => {
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await screen.findByRole("heading", { name: "Sandbox readme" });
  const handle = screen.getByRole("separator", { name: "Resize preview" });
  const before = handle.getAttribute("aria-valuenow");
  expect(before).not.toBeNull();
  fireEvent.keyDown(handle, { key: "ArrowLeft" });
  await waitFor(() => expect(handle.getAttribute("aria-valuenow")).not.toBe(before));
});

it("expands the preview across the file area and restores or closes it", async () => {
  renderPage();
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

it("opens file actions without opening the preview or offering deletion of reserved outputs", async () => {
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "File actions: README.md" }));
  expect(await screen.findByRole("menuitem", { name: "Rename" })).toBeTruthy();
  expect(screen.getByRole("menuitem", { name: "Edit content" })).toBeTruthy();
  expect(screen.getByRole("menuitem", { name: "Delete" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "File actions: outputs" })).toBeNull();
  expect(readSandboxFile).not.toHaveBeenCalled();
});

it("renames a file and updates its open preview", async () => {
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await screen.findByRole("heading", { name: "Sandbox readme" });
  fireEvent.click(screen.getByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Rename" }));
  const dialog = screen.getByRole("dialog", { name: "Rename file" });
  fireEvent.change(within(dialog).getByRole("textbox", { name: "File name" }), { target: { value: "renamed.md" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
  await waitFor(() => expect(renameSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/README.md", "renamed.md"));
  expect(await screen.findByRole("dialog", { name: "renamed.md" })).toBeTruthy();
  await waitFor(() => expect(listSandboxWorkspace).toHaveBeenCalledTimes(2));
  expect(readSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/renamed.md", false, expect.any(AbortSignal));
});

it("requires deletion confirmation, retains errors, and closes the deleted preview", async () => {
  vi.mocked(deleteSandboxFile).mockRejectedValueOnce(new Error("File not found"));
  renderPage();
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
  expect(deleteSandboxFile).toHaveBeenLastCalledWith("@personal", "/workspace/README.md");
  await waitFor(() => expect(listSandboxWorkspace).toHaveBeenCalledTimes(2));
});

it("loads complete editor content and saves with the original version", async () => {
  let content = "First line\r\n";
  vi.mocked(readSandboxFile).mockImplementation(async (_threadId, path) => ({
    thread_id: "@personal", sandbox_id: "s2c-real", path, content, encoding: "utf-8", truncated: false,
  }));
  vi.mocked(updateSandboxFile).mockImplementation(async (_threadId, _path, draft) => { content = draft; });
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  const editor = await screen.findByRole("textbox", { name: "File content" });
  expect(readSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/README.md", true, expect.any(AbortSignal));
  expect(editor).toHaveProperty("value", "First line\n");
  fireEvent.change(editor, { target: { value: "Second line\n" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(updateSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/README.md", "Second line\n", "First line\r\n"));
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "File content" })).toBeNull());
  expect(await screen.findByText("Second line")).toBeTruthy();
});

it("retains the draft on a save conflict", async () => {
  vi.mocked(updateSandboxFile).mockRejectedValueOnce(new Error("File changed. Reopen it before saving"));
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "File actions: notes.txt" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  fireEvent.change(await screen.findByRole("textbox", { name: "File content" }), { target: { value: "New draft" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "File changed. Reopen it before saving");
  expect(screen.getByRole("textbox", { name: "File content" })).toHaveProperty("value", "New draft");
});

it("cannot save a truncated editor response", async () => {
  vi.mocked(readSandboxFile).mockResolvedValue({
    thread_id: "@personal", sandbox_id: "s2c-real", path: "/workspace/README.md",
    content: "Partial content", encoding: "utf-8", truncated: true,
  });
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "This file is too large to edit");
  expect(screen.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
  expect(updateSandboxFile).not.toHaveBeenCalled();
});

it("allows entering edit mode from a line-truncated preview and saves the complete content", async () => {
  const fullContent = "Full 2500-line content\n";
  vi.mocked(readSandboxFile).mockImplementation(async (_threadId, path, editable) => ({
    thread_id: "@personal",
    sandbox_id: "s2c-real",
    path,
    content: editable ? fullContent : "Preview 2000-line slice\n",
    encoding: "utf-8",
    truncated: !editable,
  }));
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "notes.txt" }));
  expect(await screen.findByText("This preview is truncated.")).toBeTruthy();

  const dialog = screen.getByRole("dialog", { name: "notes.txt" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Edit content" }));

  const editor = await screen.findByRole("textbox", { name: "File content" });
  expect(readSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/notes.txt", true, expect.any(AbortSignal));
  expect(editor).toHaveProperty("value", fullContent);
  expect(screen.queryByText("This file is too large to edit")).toBeNull();

  fireEvent.change(editor, { target: { value: "Updated 2500-line content\n" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(updateSandboxFile).toHaveBeenCalledWith(
      "@personal",
      "/workspace/notes.txt",
      "Updated 2500-line content\n",
      fullContent,
    ),
  );
});

it("shows too large to edit only when the editable response is truncated after entering edit from preview", async () => {
  vi.mocked(readSandboxFile).mockResolvedValue({
    thread_id: "@personal",
    sandbox_id: "s2c-real",
    path: "/workspace/notes.txt",
    content: "Truncated slice",
    encoding: "utf-8",
    truncated: true,
  });
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "notes.txt" }));
  expect(await screen.findByText("This preview is truncated.")).toBeTruthy();

  const dialog = screen.getByRole("dialog", { name: "notes.txt" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Edit content" }));

  await waitFor(() =>
    expect(readSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/notes.txt", true, expect.any(AbortSignal)),
  );
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "This file is too large to edit");
  expect(screen.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
  expect(updateSandboxFile).not.toHaveBeenCalled();
});

it("does not discard a different file's editor when a previous save finishes", async () => {
  let finish!: () => void;
  vi.mocked(updateSandboxFile).mockImplementationOnce(() => new Promise<void>((resolve) => { finish = resolve; }));
  renderPage();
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
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "chart.png" }));

  const image = await screen.findByRole("img", { name: "chart.png" });
  expect(image.getAttribute("src")).toBe("blob:sandbox-preview");
  expect(downloadSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/chart.png", expect.any(AbortSignal));
  expect(readSandboxFile).not.toHaveBeenCalled();

  const dialog = screen.getByRole("dialog", { name: "chart.png" });
  expect(within(dialog).queryByRole("button", { name: "Edit content" })).toBeNull();
  expect(within(dialog).queryByRole("button", { name: "Zoom in" })).toBeNull();
  expect(within(dialog).queryByRole("button", { name: "Rotate image" })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "File actions: chart.png" }));
  expect(await screen.findByRole("menuitem", { name: "Download" })).toBeTruthy();
  expect(screen.getByRole("menuitem", { name: "Rename" })).toBeTruthy();
  expect(screen.queryByRole("menuitem", { name: "Edit content" })).toBeNull();
});

it("navigates multi-level folders via tree and clickable breadcrumbs", async () => {
  renderPage();
  await screen.findByText("README.md");

  fireEvent.click(screen.getAllByRole("button", { name: "docs" })[0]);
  expect(await screen.findByText("guide.md")).toBeTruthy();

  const nestedButtons = await screen.findAllByRole("button", { name: "nested" });
  fireEvent.click(nestedButtons.at(-1)!);
  expect(await screen.findByText("deep.txt")).toBeTruthy();

  const breadcrumb = screen.getByRole("navigation", { name: "Workspace path" });
  expect(within(breadcrumb).getByRole("button", { name: "All files" })).toBeTruthy();
  expect(within(breadcrumb).getByRole("button", { name: "docs" })).toBeTruthy();
  expect(within(breadcrumb).getByText("nested").getAttribute("aria-current")).toBe("page");

  const treeNav = screen.getByRole("navigation", { name: "Workspace folders" });
  expect(within(treeNav).getByRole("button", { name: "All files" })).toBeTruthy();
  expect(within(treeNav).getByRole("button", { name: "nested" }).getAttribute("aria-current")).toBe("page");
  fireEvent.click(within(treeNav).getByRole("button", { name: "Collapse docs" }));
  expect(within(treeNav).queryByRole("button", { name: "nested" })).toBeNull();
  fireEvent.click(within(treeNav).getByRole("button", { name: "Expand docs" }));
  expect(within(treeNav).getByRole("button", { name: "nested" })).toBeTruthy();

  fireEvent.click(within(breadcrumb).getByRole("button", { name: "docs" }));
  expect(await screen.findByText("guide.md")).toBeTruthy();

  fireEvent.click(within(breadcrumb).getByRole("button", { name: "All files" }));
  expect(await screen.findByText("README.md")).toBeTruthy();
});

it("refreshes workspace after partial upload failure and clears uploadError when opening another folder", async () => {
  vi.mocked(uploadSandboxFile)
    .mockResolvedValueOnce({
      name: "first.txt",
      path: "/workspace/first.txt",
      kind: "file",
      size: 10,
      modified_at: "2026-09-21T00:00:00Z",
      file_type: "document",
    })
    .mockRejectedValueOnce(new Error("Second file exceeds maximum allowed size for upload"));

  renderPage();
  await screen.findByText("README.md");
  const initialListCalls = vi.mocked(listSandboxWorkspace).mock.calls.length;

  const fileInput = screen.getByLabelText(/Add document|添加文档/) as HTMLInputElement;
  const f1 = new File(["one"], "first.txt", { type: "text/plain" });
  const f2 = new File(["two"], "second.txt", { type: "text/plain" });
  fireEvent.change(fileInput, { target: { files: [f1, f2] } });

  const uploadAlert = await screen.findByRole("alert");
  expect(uploadAlert.textContent).toContain("1/2");
  expect(uploadAlert.textContent).toContain("Second file exceeds maximum allowed size for upload");
  expect(uploadAlert.className).not.toContain("truncate");
  await waitFor(() => expect(listSandboxWorkspace).toHaveBeenCalledTimes(initialListCalls + 1));

  fireEvent.click(screen.getAllByRole("button", { name: "scripts" })[0]);
  await screen.findByText("tool.py");
  expect(screen.queryByRole("alert")).toBeNull();
});

it("shows non-text preview with download for binary files without calling readSandboxFile, and supports downloading from menu and header", async () => {
  renderPage();
  await screen.findByText("report.pdf");

  fireEvent.click(screen.getByRole("button", { name: "File actions: report.pdf" }));
  expect(await screen.findByRole("menuitem", { name: "Download" })).toBeTruthy();
  expect(screen.queryByRole("menuitem", { name: "Edit content" })).toBeNull();
  fireEvent.click(screen.getByRole("menuitem", { name: "Download" }));
  await waitFor(() => expect(downloadSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/report.pdf"));

  fireEvent.click(screen.getByRole("button", { name: "report.pdf" }));
  const preview = await screen.findByRole("dialog", { name: "report.pdf" });
  expect(within(preview).getByText("Download this file to view its contents.")).toBeTruthy();
  expect(within(preview).queryByRole("button", { name: "Edit content" })).toBeNull();
  expect(readSandboxFile).not.toHaveBeenCalled();

  const downloadButtons = within(preview).getAllByRole("button", { name: "Download" });
  expect(downloadButtons.length).toBeGreaterThanOrEqual(2);
  fireEvent.click(downloadButtons[0]!);
  await waitFor(() =>
    expect(downloadSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/report.pdf", expect.any(AbortSignal)),
  );
});

it("confirms before discarding unsaved edits on cancel, close, and file switch, and preserves drafts across language switch", async () => {
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "File actions: notes.txt" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  const editor = await screen.findByRole("textbox", { name: "File content" });
  fireEvent.change(editor, { target: { value: "Unsaved notes draft" } });

  // Switching language must not reload or wipe draft.
  await act(async () => {
    await i18n.changeLanguage("zh-CN");
    await i18n.changeLanguage("en");
  });
  expect((screen.getByRole("textbox", { name: "File content" }) as HTMLTextAreaElement).value).toBe("Unsaved notes draft");

  // Cancel triggers discard confirmation; keeping editing retains draft.
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  const cancelConfirm = within(await screen.findByRole("dialog", { name: "Discard unsaved changes?" }));
  fireEvent.click(cancelConfirm.getByRole("button", { name: "Keep editing" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Discard unsaved changes?" })).toBeNull());
  expect((screen.getByRole("textbox", { name: "File content" }) as HTMLTextAreaElement).value).toBe("Unsaved notes draft");

  // Close preview also triggers discard confirmation; keeping editing retains draft.
  fireEvent.click(screen.getByRole("button", { name: "Close preview" }));
  const closeConfirm = within(await screen.findByRole("dialog", { name: "Discard unsaved changes?" }));
  fireEvent.click(closeConfirm.getByRole("button", { name: "Keep editing" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Discard unsaved changes?" })).toBeNull());
  expect((screen.getByRole("textbox", { name: "File content" }) as HTMLTextAreaElement).value).toBe("Unsaved notes draft");

  // Switching to another file triggers confirmation; discarding switches to README.md.
  fireEvent.click(screen.getByRole("button", { name: "README.md" }));
  const switchConfirm = within(await screen.findByRole("dialog", { name: "Discard unsaved changes?" }));
  fireEvent.click(switchConfirm.getByRole("button", { name: "Discard changes" }));
  expect(await screen.findByRole("heading", { name: "Sandbox readme" })).toBeTruthy();
});

it("does not lock another file's editor while a previous file's save is still in flight", async () => {
  let finishNotesSave!: () => void;
  vi.mocked(updateSandboxFile).mockImplementationOnce(
    () => new Promise<void>((resolve) => { finishNotesSave = resolve; }),
  );
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "File actions: notes.txt" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  fireEvent.change(await screen.findByRole("textbox", { name: "File content" }), { target: { value: "Updated notes" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(updateSandboxFile).toHaveBeenCalledTimes(1));

  // Switch to README.md while notes.txt is still saving: README.md must remain editable and closeable.
  fireEvent.click(screen.getByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  const readmeEditor = await screen.findByRole("textbox", { name: "File content" }) as HTMLTextAreaElement;
  await waitFor(() => expect(readmeEditor.value).toBe("# Sandbox readme\n\nHello **world**."));
  expect(readmeEditor.disabled).toBe(false);
  expect(screen.getByRole("button", { name: "Cancel" }).hasAttribute("disabled")).toBe(false);
  expect(screen.getByRole("button", { name: "Close preview" }).hasAttribute("disabled")).toBe(false);

  await act(async () => finishNotesSave());
});

it("displays file sizes on file rows, shows inline validation in rename dialog, and excludes tiff from image preview", async () => {
  expect(isImagePath("/workspace/chart.png")).toBe(true);
  expect(isImagePath("/workspace/scan.tif")).toBe(false);
  expect(isImagePath("/workspace/scan.tiff")).toBe(false);

  renderPage();
  await screen.findByText("chart.png");
  const files = within(screen.getByRole("table", { name: "Workspace files" }));
  expect(files.getByText("2.0 KB")).toBeTruthy();
  expect(files.getByText("4.0 KB")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Rename" }));
  const dialog = screen.getByRole("dialog", { name: "Rename file" });
  const input = within(dialog).getByRole("textbox", { name: "File name" });
  fireEvent.change(input, { target: { value: "   " } });
  expect(within(dialog).getByRole("alert").textContent).toBe("File name cannot be empty");
  expect(within(dialog).getByRole("button", { name: "Save" }).hasAttribute("disabled")).toBe(true);

  fireEvent.change(input, { target: { value: "bad/name.md" } });
  expect(within(dialog).getByRole("alert").textContent).toBe("Invalid file name");
  expect(within(dialog).getByRole("button", { name: "Save" }).hasAttribute("disabled")).toBe(true);
  expect(renameSandboxFile).not.toHaveBeenCalled();
});

it("keeps Docker dialog accessible name clean and surfaces backend rebuild error messages", async () => {
  vi.mocked(listSandboxWorkspace).mockResolvedValueOnce({
    docker_runtime_enabled: true, thread_id: "@personal", sandbox_id: "logical", status: "running", path: "/workspace", entries: [],
  });
  vi.mocked(listDockerInstances).mockResolvedValue([
    { generation: "instance", thread_id: "t", run_id: "r-42", status: "idle", command_id: null, deadline: null },
  ]);
  vi.mocked(rebuildDockerInstance).mockRejectedValueOnce(new Error("Container is busy"));

  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "Docker instances" }));
  const dialog = await screen.findByRole("dialog", { name: "Docker instances" });
  expect(await within(dialog).findByText("Run r-42")).toBeTruthy();

  fireEvent.click(within(dialog).getByRole("button", { name: "Rebuild" }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Confirm rebuild" }));
  expect(await within(dialog).findByText("Container is busy")).toBeTruthy();
});

it("creates a folder in the displayed location and uploads a directory with its relative paths", async () => {
  vi.mocked(createWorkspaceDirectory).mockResolvedValue({ path: "/workspace/docs/资料" });
  renderPage();
  fireEvent.click((await screen.findAllByRole("button", { name: "docs" }))[0]);
  await screen.findByText("guide.md");
  fireEvent.click(screen.getByRole("button", { name: "New folder" }));
  const dialog = within(await screen.findByRole("dialog", { name: "New folder" }));
  const input = dialog.getByRole("textbox", { name: "Folder name" });
  fireEvent.change(input, { target: { value: "../outside" } });
  expect(dialog.getByRole("button", { name: "Create" })).toHaveProperty("disabled", true);
  fireEvent.change(input, { target: { value: "资料" } });
  fireEvent.click(dialog.getByRole("button", { name: "Create" }));
  await waitFor(() => expect(createWorkspaceDirectory).toHaveBeenCalledWith("/workspace/docs/资料"));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  const folder = screen.getByLabelText("Choose folder to upload");
  expect(folder.hasAttribute("webkitdirectory")).toBe(true);
  const file = new File(["bytes"], "file.txt");
  Object.defineProperty(file, "webkitRelativePath", { value: "photos/sub/file.txt" });
  fireEvent.change(folder, { target: { files: [file] } });
  await waitFor(() => expect(uploadSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/docs", file, "photos/sub/file.txt"));
});

it("searches the full personal workspace and opens a match only after confirming the file in its parent", async () => {
  vi.mocked(searchMentionFiles).mockResolvedValue([{ name: "deep.txt", path: "/workspace/docs/nested/deep.txt", is_dir: false }]);
  renderPage();
  await screen.findByText("README.md");
  fireEvent.click(screen.getByRole("button", { name: "Search workspace files" }));
  const search = await screen.findByRole("textbox", { name: "Search workspace files" });
  fireEvent.change(search, { target: { value: "deep" } });
  fireEvent.click(await screen.findByText("deep.txt"));
  expect(searchMentionFiles).toHaveBeenCalledExactlyOnceWith("deep", undefined, expect.any(AbortSignal));
  await screen.findByRole("dialog", { name: "deep.txt" });
  expect(listSandboxWorkspace).toHaveBeenCalledWith("@personal", "/workspace/docs/nested", expect.any(AbortSignal));
  expect(readSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/docs/nested/deep.txt", false, expect.any(AbortSignal));
  const tree = within(screen.getByRole("navigation", { name: "Workspace folders" }));
  expect(tree.getByRole("button", { name: "nested" }).getAttribute("aria-current")).toBe("page");
});

it("ignores stale search responses and opens directory hits without reading file content", async () => {
  let resolveOld!: (items: Awaited<ReturnType<typeof searchMentionFiles>>) => void;
  vi.mocked(searchMentionFiles).mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }))
    .mockResolvedValueOnce([{ name: "docs", path: "/workspace/docs/", is_dir: true }]);
  renderPage();
  await screen.findByText("README.md");
  fireEvent.click(screen.getByRole("button", { name: "Search workspace files" }));
  const search = await screen.findByRole("textbox", { name: "Search workspace files" });
  fireEvent.change(search, { target: { value: "old" } });
  await waitFor(() => expect(searchMentionFiles).toHaveBeenCalledTimes(1));
  fireEvent.change(search, { target: { value: "doc" } });
  await screen.findByText("/workspace/docs/");
  await act(async () => resolveOld([{ name: "old.txt", path: "/workspace/old.txt", is_dir: false }]));
  expect(vi.mocked(searchMentionFiles).mock.calls[0][2]?.aborted).toBe(true);
  expect(screen.queryByText("old.txt")).toBeNull();
  fireEvent.keyDown(search, { key: "Enter" });
  await screen.findByText("guide.md");
  expect(readSandboxFile).not.toHaveBeenCalled();
});

it("opens a linked personal file once and keeps the preview closed after refresh", async () => {
  renderPage("/sandbox?open=%2Fworkspace%2Fdocs%2Fguide.md");
  await screen.findByRole("dialog", { name: "guide.md" });
  fireEvent.click(screen.getByRole("button", { name: "Close preview" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  const before = vi.mocked(listSandboxWorkspace).mock.calls.length;
  fireEvent.click(screen.getByRole("button", { name: "Refresh workspace" }));
  await waitFor(() => expect(listSandboxWorkspace).toHaveBeenCalledTimes(before + 1));
  await screen.findByRole("button", { name: "guide.md" });
  expect(readSandboxFile).toHaveBeenCalledTimes(1);
});

it("does not follow a traversal link or fetch its content", async () => {
  renderPage("/sandbox?open=/workspace/../other/file.txt");
  await screen.findByText("README.md");
  expect(listSandboxWorkspace).toHaveBeenCalledExactlyOnceWith("@personal", "/workspace", expect.any(AbortSignal));
  expect(readSandboxFile).not.toHaveBeenCalled();
});

it("requires confirmation for recursive deletion and does not repeat successful items on retry", async () => {
  vi.mocked(deleteSandboxFile).mockRejectedValueOnce(new Error("File busy"));
  renderPage();
  await screen.findByText("README.md");
  fireEvent.click(screen.getByRole("button", { name: "Select items" }));
  expect(screen.getByRole("checkbox", { name: "Select outputs" }).getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select docs" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Select README.md" }));
  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  const dialog = within(await screen.findByRole("dialog", { name: "Delete selected items" }));
  expect(dialog.getByText(/All files and subfolders/)).toBeTruthy();
  expect(deleteWorkspaceDirectory).not.toHaveBeenCalled();
  fireEvent.click(dialog.getByRole("button", { name: "Delete" }));
  expect((await dialog.findByRole("alert")).textContent).toContain("File busy");
  expect(deleteWorkspaceDirectory).toHaveBeenCalledExactlyOnceWith("/workspace/docs");
  fireEvent.click(dialog.getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(deleteWorkspaceDirectory).toHaveBeenCalledTimes(1);
  expect(deleteSandboxFile).toHaveBeenCalledTimes(2);
  expect(deleteSandboxFile).toHaveBeenCalledWith("@personal", "/workspace/README.md");
});
