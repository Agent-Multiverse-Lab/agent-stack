import { afterEach, expect, it, vi } from "vitest";

import { apiClient } from "@/api/client";
import { deleteWorkspaceDirectory, uploadSandboxFile } from "@/api/sandbox";

afterEach(() => { vi.restoreAllMocks(); });

it("sends the relative path separately from the multipart file name only for personal uploads", async () => {
  const post = vi.spyOn(apiClient, "apiPost").mockResolvedValue({});
  const file = new File(["data"], "报告.txt");
  Object.defineProperty(file, "webkitRelativePath", { value: "docs/报告.txt" });
  await uploadSandboxFile("@personal", "/workspace/sub", file, file.webkitRelativePath);
  const form = post.mock.calls[0][1] as FormData;
  expect(form.get("thread_id")).toBe("@personal");
  expect(form.get("path")).toBe("/workspace/sub");
  expect(form.get("relative_path")).toBe("docs/报告.txt");
  expect(form.get("file")).toHaveProperty("name", "报告.txt");
  await uploadSandboxFile("session", "/workspace", file);
  expect((post.mock.calls[1][1] as FormData).has("relative_path")).toBe(false);
});

it("deletes personal directories using one encoded path without a session", async () => {
  const request = vi.spyOn(apiClient, "apiDelete").mockResolvedValue(undefined);
  await deleteWorkspaceDirectory("/workspace/a & b/#1");
  expect(request).toHaveBeenCalledExactlyOnceWith(
    "/api/sandbox/workspace/directory?path=%2Fworkspace%2Fa+%26+b%2F%231", { requiresAuth: true },
  );
});
