import { createRef } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { downloadSandboxFile, readSandboxFile } from "@/api/sandbox";
import { installBrowserStubs } from "@/test/browserStubs";
import WorkspacePreview from "./WorkspacePreview";

vi.mock("@/api/sandbox", () => ({
  readSandboxFile: vi.fn(),
  downloadSandboxFile: vi.fn(),
  updateSandboxFile: vi.fn(),
}));

beforeEach(() => {
  vi.clearAllMocks();
  installBrowserStubs();
  Object.defineProperty(Element.prototype, "getAnimations", { configurable: true, value: () => [] });
  Object.defineProperty(navigator, "pdfViewerEnabled", { configurable: true, value: true });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  Reflect.deleteProperty(navigator, "pdfViewerEnabled");
});

function preview(name: string) {
  return <WorkspacePreview
    entry={{ name, path: "/workspace/" + name, kind: "file", size: 64, modifiedAt: "" }}
    threadId="@personal" container={createRef()} returnFocus={createRef()} expanded={false}
    modal editing={false} onExpand={vi.fn()} onClose={vi.fn()} onSaved={vi.fn()} onEditingChange={vi.fn()}
  />;
}

it("previews a PDF with a fixed MIME type, reuses its download and revokes it when switching files", async () => {
  vi.mocked(downloadSandboxFile).mockResolvedValue(new Blob(["%PDF-1.7\n"], { type: "application/octet-stream" }));
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  const { rerender } = render(preview("report.PDF"));
  const object = await screen.findByTitle("report.PDF");
  expect(object.getAttribute("type")).toBe("application/pdf");
  expect(object.getAttribute("data")).toBe("blob:sandbox-preview");
  expect(URL.createObjectURL).toHaveBeenCalledWith(expect.objectContaining({ type: "application/pdf" }));
  expect(screen.queryByRole("button", { name: "Edit content" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Download" }));
  expect(click.mock.instances[0]).toHaveProperty("download", "report.PDF");
  expect(downloadSandboxFile).toHaveBeenCalledExactlyOnceWith("@personal", "/workspace/report.PDF", expect.any(AbortSignal));
  rerender(preview("data.zip"));
  await waitFor(() => expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:sandbox-preview"));
  expect(screen.queryByTitle("report.PDF")).toBeNull();
  expect(readSandboxFile).not.toHaveBeenCalled();
});

it("does not embed non-PDF bytes and keeps the download fallback", async () => {
  vi.mocked(downloadSandboxFile).mockResolvedValue(new Blob(["<h1>Fake PDF</h1>"], { type: "text/html" }));
  render(preview("fake.pdf"));
  expect(await screen.findByText("Unable to preview file")).toBeTruthy();
  expect(URL.createObjectURL).not.toHaveBeenCalled();
  expect(screen.getAllByRole("button", { name: "Download" })).toHaveLength(2);
});

const html = '<meta http-equiv="refresh" content="0;url=/"><script>alert(1)</script><h1 onclick="alert(1)">Report</h1><a href="/">Home</a><img src="/"><iframe src="/"></iframe>';

it("renders static HTML in a restricted document and retains the exact source", async () => {
  vi.mocked(readSandboxFile).mockResolvedValue({
    thread_id: "@personal", sandbox_id: "test", path: "/workspace/site.html", content: html, encoding: "utf-8", truncated: false,
  });
  render(preview("site.html"));
  const frame = await screen.findByTitle("site.html");
  expect(frame.getAttribute("sandbox")).toBe("");
  const documentText = frame.getAttribute("srcdoc");
  expect(documentText).toContain("default-src 'none'");
  expect(documentText).toContain("<h1>Report</h1>");
  expect(documentText).not.toMatch(/refresh|script|onclick|href|<img|<iframe/i);
  fireEvent.click(screen.getByRole("tab", { name: "Source code" }));
  await waitFor(() => expect(document.querySelector("pre code")?.textContent).toBe(html));
  expect(screen.queryByTitle("site.html")).toBeNull();
});

it("keeps truncated HTML in the source view", async () => {
  vi.mocked(readSandboxFile).mockResolvedValue({
    thread_id: "@personal", sandbox_id: "test", path: "/workspace/site.html", content: "<h1>Heading", encoding: "utf-8", truncated: true,
  });
  render(preview("site.html"));
  expect(await screen.findByText("This preview is truncated.")).toBeTruthy();
  expect(screen.queryByTitle("site.html")).toBeNull();
});
