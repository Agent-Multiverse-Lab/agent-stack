import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { listThreads } from "@/api/thread";
import { createWorkspaceDirectory, deleteWorkspaceFile, downloadWorkspaceFile, listWorkspace, readWorkspaceFile, renameWorkspaceFile, updateWorkspaceFile, uploadWorkspaceFile } from "@/api/workspace";
import WorkspacePage from "@/pages/workspace/WorkspacePage";
import { installBrowserStubs } from "@/test/browserStubs";

vi.mock("@/api/thread", () => ({ listThreads: vi.fn() }));
vi.mock("@/api/workspace", () => ({
  listWorkspace: vi.fn(),
  WORKSPACE_ROOT: "/home/user/workspace",
  createWorkspaceDirectory: vi.fn(),
  readWorkspaceFile: vi.fn(),
  downloadWorkspaceFile: vi.fn(),
  renameWorkspaceFile: vi.fn(),
  deleteWorkspaceFile: vi.fn(),
  updateWorkspaceFile: vi.fn(),
  uploadWorkspaceFile: vi.fn(),
}));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(renameWorkspaceFile).mockResolvedValue({ path: "/home/user/workspace/renamed.md" });
  vi.mocked(deleteWorkspaceFile).mockResolvedValue(undefined);
  vi.mocked(updateWorkspaceFile).mockResolvedValue(undefined);
  vi.mocked(downloadWorkspaceFile).mockResolvedValue(new Blob(["png-bytes"], { type: "image/png" }));
  vi.mocked(uploadWorkspaceFile).mockResolvedValue({
    name: "new-doc.md",
    path: "/home/user/workspace/new-doc.md",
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
  vi.mocked(listWorkspace).mockImplementation(async (_threadId, path = "/home/user/workspace") => ({
    thread_id: null,
    root: "/home/user/workspace",
    path,
    entries: path === "/home/user/workspace/outputs"
      ? [
          { name: "analysis-report.md", path: "/home/user/workspace/outputs/analysis-report.md", kind: "file", size: 42, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
          { name: "scene-summary.json", path: "/home/user/workspace/outputs/scene-summary.json", kind: "file", size: 18, modified_at: "2026-09-21T00:00:00Z", file_type: "data" },
        ]
      : path === "/home/user/workspace/scripts" ? [
          { name: "tool.py", path: "/home/user/workspace/scripts/tool.py", kind: "file", size: 15, modified_at: "2026-09-21T00:00:00Z", file_type: "code" },
        ]
      : path === "/home/user/workspace/docs" ? [
          { name: "guide.md", path: "/home/user/workspace/docs/guide.md", kind: "file", size: 20, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
        ] : [
          { name: "outputs", path: "/home/user/workspace/outputs", kind: "directory", size: null, modified_at: "2026-09-21T00:00:00Z" },
          { name: "notes.txt", path: "/home/user/workspace/notes.txt", kind: "file", size: 8, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
          { name: "README.md", path: "/home/user/workspace/README.md", kind: "file", size: 10, modified_at: "2026-09-21T00:00:00Z", file_type: "document" },
          { name: "chart.png", path: "/home/user/workspace/chart.png", kind: "file", size: 2048, modified_at: "2026-09-21T00:00:00Z", file_type: "image" },
          { name: "scripts", path: "/home/user/workspace/scripts", kind: "directory", size: null, modified_at: "2026-09-21T00:00:00Z" },
          { name: "docs", path: "/home/user/workspace/docs", kind: "directory", size: null, modified_at: "2026-09-21T00:00:00Z" },
        ],
  }));
  vi.mocked(readWorkspaceFile).mockImplementation(async (_threadId, path) => ({
    thread_id: null,
    path,
    content: path.endsWith("README.md") ? "# Workspace readme\n\nHello **world**." : "Notes content",
    encoding: "utf-8",
    truncated: false,
  }));
});

it("shows all personal folders including outputs", async () => {
  render(<WorkspacePage />);
  await screen.findByText("README.md");
  expect(screen.getAllByText("outputs").length).toBeGreaterThan(0);

  const scripts = await screen.findAllByRole("button", { name: "scripts" });
  fireEvent.click(scripts.at(-1)!);
  expect(await screen.findByText("tool.py")).toBeTruthy();
  expect(listWorkspace).toHaveBeenCalledWith("", "/home/user/workspace/scripts");
});

it("uploads a document from the left sidebar", async () => {
  render(<WorkspacePage />);
  await screen.findByText("README.md");
  const uploadButton = screen.getByRole("button", { name: /Add document|添加文档/ });
  expect(uploadButton).toBeTruthy();

  const fileInput = screen.getByLabelText(/Add document|添加文档/) as HTMLInputElement;
  const file = new File(["test file content"], "uploaded.txt", { type: "text/plain" });
  fireEvent.change(fileInput, { target: { files: [file] } });

  await waitFor(() => {
    expect(uploadWorkspaceFile).toHaveBeenCalledWith("", "/home/user/workspace", file);
  });
});

it("filters the flat file list", async () => {
  render(<WorkspacePage />);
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
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  expect(await screen.findByRole("heading", { name: "Workspace readme" })).toBeTruthy();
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
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  expect(await screen.findByRole("heading", { name: "Workspace readme" })).toBeTruthy();
  expect(readWorkspaceFile).toHaveBeenCalledWith("", "/home/user/workspace/README.md");
  fireEvent.click(screen.getByRole("tab", { name: "Source code" }));
  await waitFor(() => expect(document.querySelector("pre code")?.textContent).toBe("# Workspace readme\n\nHello **world**."));
});

it("does not replace a newer preview with a late file response", async () => {
  let finish!: (value: Awaited<ReturnType<typeof readWorkspaceFile>>) => void;
  vi.mocked(readWorkspaceFile).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await waitFor(() => expect(readWorkspaceFile).toHaveBeenCalledWith("", "/home/user/workspace/README.md"));
  fireEvent.click(screen.getByRole("button", { name: "notes.txt" }));
  expect(await screen.findByText("Notes content")).toBeTruthy();
  await act(async () => finish({ thread_id: null, path: "/home/user/workspace/README.md", content: "Stale content", encoding: "utf-8", truncated: false }));
  expect(screen.queryByText("Stale content")).toBeNull();
  expect(screen.getByText("Notes content")).toBeTruthy();
});

it("ignores a late directory response after navigating elsewhere", async () => {
  let finish!: (value: Awaited<ReturnType<typeof listWorkspace>>) => void;
  render(<WorkspacePage />);
  await screen.findByText("README.md");
  vi.mocked(listWorkspace).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  fireEvent.click(screen.getAllByRole("button", { name: "docs" })[0]);
  await waitFor(() => expect(listWorkspace).toHaveBeenCalledWith("", "/home/user/workspace/docs"));
  fireEvent.click(screen.getByRole("button", { name: "scripts" }));
  await waitFor(() => expect(listWorkspace).toHaveBeenCalledWith("", "/home/user/workspace/scripts"));
  await screen.findByText("tool.py");
  await act(async () => finish({ thread_id: null, root: "/home/user/workspace", path: "/home/user/workspace/docs", entries: [{ name: "late.txt", path: "/home/user/workspace/docs/late.txt", kind: "file", size: 4, modified_at: "" }] }));
  expect(screen.queryByText("late.txt")).toBeNull();
});

it("retries a directory error using refresh", async () => {
  vi.mocked(listWorkspace).mockRejectedValueOnce(new Error("Sandbox unavailable"));
  render(<WorkspacePage />);
  expect(await screen.findByRole("alert")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Refresh workspace" }));
  expect(await screen.findByText("README.md")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("shows a file read error inside the drawer", async () => {
  vi.mocked(readWorkspaceFile).mockRejectedValueOnce(new Error("Binary preview is unavailable"));
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  expect(await screen.findByText("Binary preview is unavailable")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Close preview" })).toBeTruthy();
});

it("creates a folder and refreshes the personal directory", async () => {
  vi.mocked(createWorkspaceDirectory).mockResolvedValue({ path: "/home/user/workspace/projects" });
  render(<WorkspacePage />);
  await screen.findByText("README.md");
  fireEvent.click(screen.getByRole("button", { name: "New folder" }));
  fireEvent.change(await screen.findByRole("textbox", { name: "Folder name" }), { target: { value: "projects" } });
  fireEvent.click(screen.getByRole("button", { name: "Create" }));
  await waitFor(() => expect(createWorkspaceDirectory).toHaveBeenCalledWith("/home/user/workspace/projects"));
  await waitFor(() => expect(listWorkspace).toHaveBeenCalledTimes(2));
});

it("opens the personal workspace without any session", async () => {
  render(<WorkspacePage />);
  await screen.findByText("README.md");
  expect(listThreads).not.toHaveBeenCalled();
  expect(listWorkspace).toHaveBeenCalledWith("", "/home/user/workspace");
});

it("resizes the preview with the shadcn keyboard handle", async () => {
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await screen.findByRole("heading", { name: "Workspace readme" });
  const handle = screen.getByRole("separator", { name: "Resize preview" });
  const before = handle.getAttribute("aria-valuenow");
  expect(before).not.toBeNull();
  fireEvent.keyDown(handle, { key: "ArrowLeft" });
  await waitFor(() => expect(handle.getAttribute("aria-valuenow")).not.toBe(before));
});

it("expands the preview across the file area and restores or closes it", async () => {
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await screen.findByRole("heading", { name: "Workspace readme" });
  const files = document.getElementById("workspace-files")!;
  const preview = document.getElementById("workspace-preview")!;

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
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "File actions: README.md" }));
  expect(await screen.findByRole("menuitem", { name: "Rename" })).toBeTruthy();
  expect(screen.getByRole("menuitem", { name: "Edit content" })).toBeTruthy();
  expect(screen.getByRole("menuitem", { name: "Delete" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "File actions: outputs" })).toBeNull();
  expect(readWorkspaceFile).not.toHaveBeenCalled();
});

it("renames a file and updates its open preview", async () => {
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await screen.findByRole("heading", { name: "Workspace readme" });
  fireEvent.click(screen.getByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Rename" }));
  const dialog = screen.getByRole("dialog", { name: "Rename file" });
  fireEvent.change(within(dialog).getByRole("textbox", { name: "File name" }), { target: { value: "renamed.md" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
  await waitFor(() => expect(renameWorkspaceFile).toHaveBeenCalledWith("", "/home/user/workspace/README.md", "renamed.md"));
  expect(await screen.findByRole("dialog", { name: "renamed.md" })).toBeTruthy();
  await waitFor(() => expect(listWorkspace).toHaveBeenCalledTimes(2));
  expect(readWorkspaceFile).toHaveBeenCalledWith("", "/home/user/workspace/renamed.md");
});

it("requires deletion confirmation, retains errors, and closes the deleted preview", async () => {
  vi.mocked(deleteWorkspaceFile).mockRejectedValueOnce(new Error("File not found"));
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "README.md" }));
  await screen.findByRole("heading", { name: "Workspace readme" });
  const preview = screen.getByRole("dialog", { name: "README.md" });
  fireEvent.click(screen.getByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Delete" }));
  expect(deleteWorkspaceFile).not.toHaveBeenCalled();
  const dialog = screen.getByRole("dialog", { name: "Delete file" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
  expect(await within(dialog).findByRole("alert")).toHaveProperty("textContent", "File not found");
  expect(preview.isConnected).toBe(true);
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(deleteWorkspaceFile).toHaveBeenLastCalledWith("", "/home/user/workspace/README.md");
  await waitFor(() => expect(listWorkspace).toHaveBeenCalledTimes(2));
});

it("loads complete editor content and saves with the original version", async () => {
  let content = "First line\r\n";
  vi.mocked(readWorkspaceFile).mockImplementation(async (_threadId, path) => ({
    thread_id: null, path, content, encoding: "utf-8", truncated: false,
  }));
  vi.mocked(updateWorkspaceFile).mockImplementation(async (_threadId, _path, draft) => { content = draft; });
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  const editor = await screen.findByRole("textbox", { name: "File content" });
  expect(readWorkspaceFile).toHaveBeenCalledWith("", "/home/user/workspace/README.md", true);
  expect(editor).toHaveProperty("value", "First line\n");
  fireEvent.change(editor, { target: { value: "Second line\n" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(updateWorkspaceFile).toHaveBeenCalledWith("", "/home/user/workspace/README.md", "Second line\n", "First line\r\n"));
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "File content" })).toBeNull());
  expect(await screen.findByText("Second line")).toBeTruthy();
});

it("retains the draft on a save conflict", async () => {
  vi.mocked(updateWorkspaceFile).mockRejectedValueOnce(new Error("File changed. Reopen it before saving"));
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "File actions: notes.txt" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  fireEvent.change(await screen.findByRole("textbox", { name: "File content" }), { target: { value: "New draft" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "File changed. Reopen it before saving");
  expect(screen.getByRole("textbox", { name: "File content" })).toHaveProperty("value", "New draft");
});

it("cannot save a truncated editor response", async () => {
  vi.mocked(readWorkspaceFile).mockResolvedValue({
    thread_id: null, path: "/home/user/workspace/README.md",
    content: "Partial content", encoding: "utf-8", truncated: true,
  });
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "This file is too large to edit");
  expect(screen.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
  expect(updateWorkspaceFile).not.toHaveBeenCalled();
});

it("does not discard a different file's editor when a previous save finishes", async () => {
  let finish!: () => void;
  vi.mocked(updateWorkspaceFile).mockImplementationOnce(() => new Promise<void>((resolve) => { finish = resolve; }));
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "File actions: notes.txt" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  fireEvent.change(await screen.findByRole("textbox", { name: "File content" }), { target: { value: "Saved notes" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(updateWorkspaceFile).toHaveBeenCalled());
  fireEvent.click(screen.getByRole("button", { name: "File actions: README.md" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit content" }));
  await waitFor(() => expect(screen.getByRole("textbox", { name: "File content" })).toHaveProperty("value", "# Workspace readme\n\nHello **world**."));
  await act(async () => finish());
  expect(screen.getByRole("textbox", { name: "File content" })).toHaveProperty("value", "# Workspace readme\n\nHello **world**.");
});

it("previews an image file without requesting UTF-8 text or offering text editing", async () => {
  render(<WorkspacePage />);
  fireEvent.click(await screen.findByRole("button", { name: "chart.png" }));

  const image = await screen.findByRole("img", { name: "chart.png" });
  expect(image.getAttribute("src")).toBe("blob:workspace-preview");
  expect(downloadWorkspaceFile).toHaveBeenCalledWith("", "/home/user/workspace/chart.png");
  expect(readWorkspaceFile).not.toHaveBeenCalled();

  const dialog = screen.getByRole("dialog", { name: "chart.png" });
  expect(within(dialog).queryByRole("button", { name: "Edit content" })).toBeNull();
  expect(within(dialog).queryByRole("button", { name: "Zoom in" })).toBeNull();
  expect(within(dialog).queryByRole("button", { name: "Rotate image" })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "File actions: chart.png" }));
  expect(await screen.findByRole("menuitem", { name: "Rename" })).toBeTruthy();
  expect(screen.queryByRole("menuitem", { name: "Edit content" })).toBeNull();
});
