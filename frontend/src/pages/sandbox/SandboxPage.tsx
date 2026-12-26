import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { FolderOpen, RefreshCw, Search, X } from "lucide-react";
import type { PanelImperativeHandle } from "react-resizable-panels";
import { toast } from "sonner";

import { listThreads } from "@/api/thread";
import { downloadSandboxFile, listSandboxWorkspace, uploadSandboxFile } from "@/api/sandbox";
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty";
import { Input } from "@/components/ui/input";
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable";
import { Spinner } from "@/components/ui/spinner";
import i18n, { useTranslation } from "@/i18n";
import DockerRuntime from "@/pages/sandbox/components/DockerRuntime";
import WorkspaceFileList from "@/pages/sandbox/components/WorkspaceFileList";
import WorkspaceFileDialog from "@/pages/sandbox/components/WorkspaceFileDialog";
import WorkspacePreview, { triggerBlobDownload } from "@/pages/sandbox/components/WorkspacePreview";
import WorkspaceTree from "@/pages/sandbox/components/WorkspaceTree";
import type { WorkspaceEntry, WorkspaceTreeNode } from "@/pages/sandbox/types";

function buildTree(entriesByPath: Record<string, WorkspaceEntry[]>): WorkspaceTreeNode[] {
  const buildNode = (name: string, path: string): WorkspaceTreeNode => ({
    name, path,
    children: (entriesByPath[path] ?? [])
      .filter((entry) => entry.kind === "directory" && !(path === "/workspace" && entry.name === "outputs"))
      .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }))
      .map((entry) => buildNode(entry.name, entry.path)),
  });
  return [buildNode("workspace", "/workspace")];
}

export default function SandboxPage() {
  const { t } = useTranslation();
  const [threadId, setThreadId] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    void listThreads({ limit: 1 }).then((response) => {
      if (!active) return;
      setThreadId(response.items[0]?.thread_id ?? "");
    }).catch((caught: unknown) => {
      if (active) setError(caught instanceof Error ? caught.message : i18n.t("Request failed"));
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [revision]);

  if (loading) {
    return (
      <div className="flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden bg-background text-foreground">
        <header className="flex h-12 shrink-0 items-center justify-between border-b border-border bg-card px-(--page-padding)">
          <h1 className="text-sm font-medium">{t("Workspace")}</h1>
        </header>
        <div className="grid min-h-0 flex-1 place-items-center" role="status" aria-label={t("Loading...")}><Spinner /></div>
      </div>
    );
  }
  if (error) {
    return (
      <div className="flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden bg-background text-foreground">
        <header className="flex h-12 shrink-0 items-center justify-between border-b border-border bg-card px-(--page-padding)">
          <h1 className="text-sm font-medium">{t("Workspace")}</h1>
          <Button variant="ghost" size="icon-sm" aria-label={t("Refresh workspace")} onClick={() => setRevision((value) => value + 1)}><RefreshCw /></Button>
        </header>
        <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-3 px-6 text-center" role="alert">
          <p className="text-sm font-medium">{t("Load failed")}</p>
          <p className="max-w-lg text-sm text-muted-foreground">{error}</p>
          <Button type="button" variant="outline" size="sm" onClick={() => setRevision((value) => value + 1)}>
            {t("Retry")}
          </Button>
        </div>
      </div>
    );
  }
  if (!threadId) {
    return (
      <div className="flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden bg-background text-foreground">
        <header className="flex h-12 shrink-0 items-center justify-between border-b border-border bg-card px-(--page-padding)">
          <h1 className="text-sm font-medium">{t("Workspace")}</h1>
          <Button variant="ghost" size="icon-sm" aria-label={t("Refresh workspace")} onClick={() => setRevision((value) => value + 1)}><RefreshCw /></Button>
        </header>
        <Empty className="min-h-0 flex-1">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <FolderOpen aria-hidden="true" />
            </EmptyMedia>
            <EmptyTitle role="status">{t("No sessions")}</EmptyTitle>
            <EmptyDescription>{t("Start a session to view workspace files")}</EmptyDescription>
          </EmptyHeader>
        </Empty>
      </div>
    );
  }
  return <SandboxWorkspace key={threadId} threadId={threadId} />;
}

function SandboxWorkspace({ threadId }: { threadId: string }) {
  const { t } = useTranslation();
  const [currentPath, setCurrentPath] = useState("/workspace");
  const [entriesByPath, setEntriesByPath] = useState<Record<string, WorkspaceEntry[]>>({});
  const [selectedEntry, setSelectedEntry] = useState<WorkspaceEntry | null>(null);
  const [editing, setEditing] = useState(false);
  const editorDirtyRef = useRef(false);
  const [pendingAction, setPendingAction] = useState<(() => void) | null>(null);
  const [fileAction, setFileAction] = useState<{ entry: WorkspaceEntry; action: "rename" | "delete" } | null>(null);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const previewPanel = useRef<PanelImperativeHandle>(null);
  const previewContainer = useRef<HTMLDivElement>(null);
  const returnFocus = useRef<HTMLElement>(null);
  const [dockerEnabled, setDockerEnabled] = useState(false);
  const previewOpen = selectedEntry !== null;

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    void listSandboxWorkspace(threadId, currentPath, controller.signal).then((response) => {
      if (controller.signal.aborted) return;
      setDockerEnabled(response.docker_runtime_enabled === true);
      const filteredEntries = response.entries.filter(
        (entry) => !(currentPath === "/workspace" && entry.name === "outputs")
      );
      const entries: WorkspaceEntry[] = filteredEntries.map((entry) => ({
        name: entry.name, path: entry.path, kind: entry.kind,
        size: entry.size, modifiedAt: entry.modified_at, fileType: entry.file_type ?? undefined,
      }));
      setEntriesByPath((previous) => ({ ...previous, [currentPath]: entries }));
    }).catch((caught: unknown) => {
      if (controller.signal.aborted) return;
      setError(caught instanceof Error ? caught.message : i18n.t("Request failed"));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => { controller.abort(); };
  }, [currentPath, revision, threadId]);

  useEffect(() => {
    // Wait for the panel group to register the updated size constraints.
    const frame = requestAnimationFrame(() => {
      if (previewOpen) previewPanel.current?.resize(expanded ? "100%" : "44%");
      else previewPanel.current?.collapse();
    });
    return () => cancelAnimationFrame(frame);
  }, [previewOpen, expanded]);

  const nodes = useMemo(() => buildTree(entriesByPath), [entriesByPath]);
  const pathSegments = useMemo(
    () =>
      currentPath.startsWith("/workspace/")
        ? currentPath.slice("/workspace/".length).split("/").filter(Boolean)
        : [],
    [currentPath],
  );

  function closePreviewImmediate() {
    setSelectedEntry(null);
    setExpanded(false);
    setEditing(false);
    editorDirtyRef.current = false;
  }

  function guardUnsavedEdits(action: () => void) {
    if (editing && editorDirtyRef.current) {
      setPendingAction(() => action);
      return;
    }
    action();
  }

  function openFolderImmediate(path: string) {
    closePreviewImmediate();
    setQuery("");
    setUploadError("");
    if (path === currentPath) setRevision((value) => value + 1);
    else { setLoading(true); setCurrentPath(path); }
  }

  function openFolder(path: string) {
    guardUnsavedEdits(() => openFolderImmediate(path));
  }

  async function handleDownload(entry: WorkspaceEntry) {
    try {
      const blob = await downloadSandboxFile(threadId, entry.path);
      triggerBlobDownload(blob, entry.name);
    } catch (caught: unknown) {
      toast.error(caught instanceof Error ? caught.message : t("Request failed"));
    }
  }

  async function handleUpload(files: File[]) {
    if (!files.length) return;
    setUploading(true);
    setUploadError("");
    let uploadedCount = 0;
    try {
      for (const file of files) {
        await uploadSandboxFile(threadId, currentPath, file);
        uploadedCount += 1;
      }
      toast.success(t("Successfully uploaded {{files}} file(s)", { files: uploadedCount }));
    } catch (caught: unknown) {
      setUploadError(caught instanceof Error ? caught.message : t("Upload failed"));
    } finally {
      if (uploadedCount > 0) {
        setRevision((value) => value + 1);
      }
      setUploading(false);
    }
  }

  const tree = (
    <WorkspaceTree
      nodes={nodes}
      currentPath={currentPath}
      onSelect={openFolder}
      onUpload={handleUpload}
      isUploading={uploading}
      uploadError={uploadError}
    />
  );

  const files = (
    <section inert={expanded} aria-label={t("Workspace files")} className="flex h-full min-w-0 flex-col overflow-hidden bg-card">
      <div className="min-h-0 flex-1 overflow-auto" aria-busy={loading}>
        {loading ? <div role="status" aria-label={t("Loading...")} className="grid h-40 place-items-center"><Spinner /></div>
          : error ? (
            <div role="alert" className="flex min-h-48 flex-col items-center justify-center gap-3 px-6 py-10 text-center">
              <p className="text-sm font-medium">{t("Load failed")}</p>
              <p className="max-w-lg text-sm text-muted-foreground">{error}</p>
              <Button type="button" variant="outline" size="sm" onClick={() => setRevision((value) => value + 1)}>
                {t("Retry")}
              </Button>
            </div>
          )
          : <WorkspaceFileList
              entries={entriesByPath[currentPath] ?? []}
              selectedPath={selectedEntry?.path ?? null}
              query={query}
              onOpenFolder={openFolder}
              onDownload={(entry) => void handleDownload(entry)}
              onSelect={(entry) => {
                const opener = document.activeElement as HTMLElement;
                guardUnsavedEdits(() => {
                  returnFocus.current = opener;
                  editorDirtyRef.current = false;
                  setEditing(false);
                  setSelectedEntry(entry);
                });
              }}
              onAction={(entry, action) => {
                if (action === "edit") {
                  const opener = document.activeElement as HTMLElement;
                  guardUnsavedEdits(() => {
                    returnFocus.current = opener;
                    editorDirtyRef.current = false;
                    setSelectedEntry(entry);
                    setEditing(true);
                  });
                } else setFileAction({ entry, action });
              }}
            />}
      </div>
    </section>
  );

  return (
    <div className="flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden bg-background text-foreground">
      <header className="flex h-12 shrink-0 items-center justify-between gap-4 border-b border-border bg-card px-(--page-padding)">
        <div className="flex min-w-0 items-center gap-2">
          <Breadcrumb aria-label={t("Workspace path")} className="min-w-0">
            <BreadcrumbList className="flex-nowrap">
              <BreadcrumbItem className="shrink-0">
                {pathSegments.length === 0 ? (
                  <h1 className="text-sm font-medium text-foreground">{t("Workspace")}</h1>
                ) : (
                  <h1 className="text-sm font-medium">
                    <BreadcrumbLink
                      render={
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="-ml-2 h-7 px-2 text-sm font-medium text-muted-foreground hover:text-foreground"
                          onClick={() => openFolder("/workspace")}
                        />
                      }
                    >
                      {t("Workspace")}
                    </BreadcrumbLink>
                  </h1>
                )}
              </BreadcrumbItem>
              {pathSegments.map((segment, index) => {
                const segmentPath = `/workspace/${pathSegments.slice(0, index + 1).join("/")}`;
                const isLast = index === pathSegments.length - 1;
                return (
                  <Fragment key={segmentPath}>
                    <BreadcrumbSeparator />
                    <BreadcrumbItem className="min-w-0">
                      {isLast ? (
                        <BreadcrumbPage className="truncate font-medium">
                          {segment}
                        </BreadcrumbPage>
                      ) : (
                        <BreadcrumbLink
                          render={
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              className="h-7 max-w-40 truncate px-1.5 text-sm font-normal text-muted-foreground hover:text-foreground"
                              onClick={() => openFolder(segmentPath)}
                            />
                          }
                        >
                          {segment}
                        </BreadcrumbLink>
                      )}
                    </BreadcrumbItem>
                  </Fragment>
                );
              })}
            </BreadcrumbList>
          </Breadcrumb>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {dockerEnabled && <DockerRuntime />}
          {searchOpen && (
            <Input autoFocus value={query} onChange={(event) => setQuery(event.target.value)} aria-label={t("Filter this folder")}
              className="h-8 w-52 rounded-md bg-background shadow-none"
              onKeyDown={(event) => { if (event.key === "Escape") { setQuery(""); setSearchOpen(false); } }} />
          )}
          <Button variant="ghost" size="icon-sm" className="rounded-md" aria-label={t(searchOpen ? "Close search" : "Filter this folder")}
            aria-expanded={searchOpen} onClick={() => { setSearchOpen(!searchOpen); setQuery(""); }}>
            {searchOpen ? <X /> : <Search />}
          </Button>
          <Button variant="ghost" size="icon-sm" className="rounded-md" disabled={loading}
            aria-label={t("Refresh workspace")} onClick={() => setRevision((value) => value + 1)}>
            <RefreshCw className={loading ? "animate-spin motion-reduce:animate-none" : undefined} />
          </Button>
        </div>
      </header>

      <section aria-label={t("Workspace")} className="flex min-h-0 min-w-0 flex-1 overflow-hidden">
        <aside className="flex shrink-0 flex-col border-r border-border bg-card">
          <div className="min-h-0 flex-1 overflow-hidden">
            {tree}
          </div>
        </aside>
        <ResizablePanelGroup orientation="horizontal" className="min-h-0 min-w-0 flex-1">
          <ResizablePanel id="sandbox-files" defaultSize="100%" minSize={expanded ? "0%" : "240px"}>
            {files}
          </ResizablePanel>
          <ResizableHandle aria-label={t("Resize preview")} disabled={!previewOpen || expanded}
            className={previewOpen && !expanded
              ? "w-1 bg-transparent after:bg-transparent before:h-8 before:w-0.5 before:rounded-full before:bg-border"
              : "hidden"} />
          <ResizablePanel id="sandbox-preview" panelRef={previewPanel} defaultSize="0%" collapsedSize="0%"
            minSize="280px" maxSize={expanded ? "100%" : "70%"} collapsible={!previewOpen}>
            <div ref={previewContainer} className="relative h-full min-w-0 overflow-hidden bg-card" />
          </ResizablePanel>
        </ResizablePanelGroup>
        <WorkspacePreview
          threadId={threadId}
          entry={selectedEntry}
          container={previewContainer}
          editing={editing}
          onEditingChange={(next) => {
            if (!next) {
              guardUnsavedEdits(() => {
                editorDirtyRef.current = false;
                setEditing(false);
              });
            } else {
              setEditing(true);
            }
          }}
          onSaved={() => setRevision((value) => value + 1)}
          onDirtyChange={(dirty) => { editorDirtyRef.current = dirty; }}
          expanded={expanded}
          onExpand={() => setExpanded((value) => !value)}
          onClose={() => guardUnsavedEdits(closePreviewImmediate)}
          returnFocus={returnFocus}
        />
        {fileAction && <WorkspaceFileDialog key={`${fileAction.action}:${fileAction.entry.path}`}
          threadId={threadId} entry={fileAction.entry} action={fileAction.action}
          onClose={() => setFileAction(null)} onComplete={(path) => {
            if (selectedEntry?.path === fileAction.entry.path) {
              if (path) {
                setSelectedEntry({ ...selectedEntry, path, name: path.split("/").at(-1)! });
                setEditing(false);
                editorDirtyRef.current = false;
              } else closePreviewImmediate();
            }
            setFileAction(null);
            setRevision((value) => value + 1);
          }} />}
        <Dialog open={pendingAction !== null} onOpenChange={(open) => { if (!open) setPendingAction(null); }}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("Discard unsaved changes?")}</DialogTitle>
              <DialogDescription>{t("Your unsaved changes will be lost.")}</DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button type="button" variant="ghost" onClick={() => setPendingAction(null)}>
                {t("Keep editing")}
              </Button>
              <Button
                type="button"
                variant="destructive"
                onClick={() => {
                  const next = pendingAction;
                  setPendingAction(null);
                  editorDirtyRef.current = false;
                  next?.();
                }}
              >
                {t("Discard changes")}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </section>
    </div>
  );
}
