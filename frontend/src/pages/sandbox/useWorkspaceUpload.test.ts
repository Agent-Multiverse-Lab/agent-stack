import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { DragEvent } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { uploadSandboxFile } from "@/api/sandbox";
import { useWorkspaceUpload } from "./useWorkspaceUpload";

vi.mock("@/api/sandbox", () => ({ uploadSandboxFile: vi.fn() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

function files(...paths: string[]) {
  return paths.map((path) => {
    const file = new File(["test"], path.split("/").at(-1) || "file.txt");
    Object.defineProperty(file, "webkitRelativePath", { value: path });
    return file;
  }) as unknown as FileList;
}

it("keeps the chosen folder structure, uploads sequentially and reports partial success", async () => {
  const refresh = vi.fn();
  const { result, rerender } = renderHook((path) => useWorkspaceUpload(path, refresh), { initialProps: "/workspace/docs" });
  const selection = files(" root/sub/file.txt", " root/.env", " root/last.txt");
  let finish!: () => void;
  vi.mocked(uploadSandboxFile)
    .mockImplementationOnce(() => new Promise((resolve) => {
      finish = () => resolve({ kind: "file", name: "file.txt", path: "/workspace/docs/ root/sub/file.txt", size: 4, modified_at: "" });
    }))
    .mockRejectedValueOnce(new Error("File exists"));
  act(() => result.current.onFiles(selection, true));
  await waitFor(() => expect(uploadSandboxFile).toHaveBeenCalledExactlyOnceWith(
    "@personal", "/workspace/docs", selection[0], " root/sub/file.txt",
  ));
  expect(result.current.progress).toBe("Uploaded 0 of 3");
  act(() => result.current.onFiles(selection, true));
  await act(async () => finish());
  expect(uploadSandboxFile).toHaveBeenCalledTimes(2);
  expect(uploadSandboxFile).toHaveBeenLastCalledWith("@personal", "/workspace/docs", selection[1], " root/.env");
  expect(result.current.uploadError).toBe("Upload stopped at  root/.env (1/3 uploaded). File exists");
  expect(refresh).toHaveBeenCalledOnce();
  expect(result.current.uploading).toBe(false);
  rerender("/workspace");
  expect(result.current.uploadError).toBe("");
});

it.each([
  "file.txt", "", "/absolute/file.txt", "C:/file.txt", "root/../file.txt", "root/./file.txt",
  "root//file.txt", "root/sub\\folder/file.txt", "root /file.txt", "root/\u0001/file.txt",
  "root/".repeat(64) + "file.txt", "文".repeat(86) + "/file.txt",
])("rejects invalid folder paths before uploading any file (%s)", async (path) => {
  const refresh = vi.fn();
  const { result } = renderHook(() => useWorkspaceUpload("/workspace", refresh));
  await act(async () => result.current.onFiles(files("root/first.txt", path), true));
  expect(result.current.uploadError).toMatch(/Invalid upload path/);
  expect(uploadSandboxFile).not.toHaveBeenCalled();
  expect(refresh).not.toHaveBeenCalled();
});

it("checks the entire selection for oversized files before sending the first file", async () => {
  const { result } = renderHook(() => useWorkspaceUpload("/workspace", vi.fn()));
  const selection = files("ok.txt", "large.bin");
  Object.defineProperty(selection[1], "size", { value: 128 * 1024 * 1024 + 1 });
  await act(async () => result.current.onFiles(selection, false));
  expect(result.current.uploadError).toContain("large.bin exceeds the 128 MiB upload limit");
  expect(uploadSandboxFile).not.toHaveBeenCalled();
});

function directory(name: string, ...batches: object[][]) {
  return {
    name, isDirectory: true,
    createReader: () => ({ readEntries: (resolve: (batch: object[]) => void) => resolve(batches.shift() ?? []) }),
  };
}

function fileEntry(name: string) {
  return { name, isFile: true, file: (resolve: (file: File) => void) => resolve(new File(["test"], name)) };
}

it("reads all batches of a dragged folder and collects top-level files before the drag store closes", async () => {
  const refresh = vi.fn();
  const { result } = renderHook(() => useWorkspaceUpload("/workspace", refresh));
  const root = directory("root", [fileEntry("a")], [directory("nested", [fileEntry("b")])]);
  const items = [
    { kind: "file", webkitGetAsEntry: () => root },
    { kind: "file", getAsFile: () => new File(["test"], "top") },
  ];
  const event = { dataTransfer: { items, files: [], types: ["Files"] }, preventDefault: vi.fn() } as unknown as DragEvent<HTMLElement>;
  act(() => result.current.dropProps.onDragOver(event));
  expect(result.current.dragging).toBe(true);
  await act(async () => {
    result.current.dropProps.onDrop(event);
    items.length = 0;
  });
  expect(result.current.dragging).toBe(false);
  expect(vi.mocked(uploadSandboxFile).mock.calls.map((call) => call[3])).toEqual(["top", "root/a", "root/nested/b"]);
  expect(refresh).toHaveBeenCalledOnce();
});

it("uses the file list if the browser lacks the entry API", async () => {
  const { result } = renderHook(() => useWorkspaceUpload("/workspace", vi.fn()));
  const selection = files("file.txt");
  const event = { dataTransfer: { files: selection }, preventDefault: vi.fn() } as unknown as DragEvent<HTMLElement>;
  await act(async () => result.current.dropProps.onDrop(event));
  expect(uploadSandboxFile).toHaveBeenCalledExactlyOnceWith("@personal", "/workspace", selection[0], "file.txt");
});

it("prevents a file and folder collision before any upload", async () => {
  const { result } = renderHook(() => useWorkspaceUpload("/workspace", vi.fn()));
  await act(async () => result.current.onFiles(files("root/report/a", "root/report"), true));
  expect(result.current.uploadError).toContain("Invalid upload path for root/report");
  expect(uploadSandboxFile).not.toHaveBeenCalled();
});

it("keeps the original destination after navigation and does not show a stale error in another folder", async () => {
  const { result, rerender } = renderHook((path) => useWorkspaceUpload(path, vi.fn()), { initialProps: "/workspace" });
  let rejectUpload!: (error: Error) => void;
  vi.mocked(uploadSandboxFile).mockImplementationOnce(() => new Promise((_, reject) => { rejectUpload = reject; }));
  await act(async () => result.current.onFiles(files("report.txt"), false));
  rerender("/workspace/sub");
  await act(async () => rejectUpload(new Error("File exists")));
  expect(uploadSandboxFile).toHaveBeenCalledWith("@personal", "/workspace", expect.any(File), "report.txt");
  expect(result.current.uploadError).toBe("");
  expect(result.current.uploading).toBe(false);
});
