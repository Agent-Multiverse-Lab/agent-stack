import { type ReactNode, Fragment, useEffect, useEffectEvent, useMemo, useRef, useState } from "react";
import { FolderUp, ListFilter, ListChecks, PanelLeft, RefreshCw, Trash2, Upload, X } from "lucide-react";
import type { PanelImperativeHandle } from "react-resizable-panels";
import { useSearchParams } from "react-router";
import { toast } from "sonner";

import { NewFolder } from "@/components/common/new-folder";
import { downloadSandboxFile, listSandboxWorkspace } from "@/api/sandbox";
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
import { Input } from "@/components/ui/input";
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable";
import { Spinner } from "@/components/ui/spinner";
import i18n, { useTranslation } from "@/i18n";
import { cn } from "@/lib/utils";
import DockerRuntime from "@/pages/sandbox/components/DockerRuntime";
import WorkspaceFileList from "@/pages/sandbox/components/WorkspaceFileList";
import WorkspaceFileDialog from "@/pages/sandbox/components/WorkspaceFileDialog";
import WorkspacePreview, { triggerBlobDownload } from "@/pages/sandbox/components/WorkspacePreview";
import { WorkspaceSearch } from "@/pages/sandbox/components/WorkspaceSearch";
import { useWorkspaceUpload } from "@/pages/sandbox/useWorkspaceUpload";
import WorkspaceTree from "@/pages/sandbox/components/WorkspaceTree";
import type { WorkspaceEntry, WorkspaceTreeNode } from "@/pages/sandbox/types";

function buildTree(entriesByPath: Record<string, WorkspaceEntry[]>, currentPath: string): WorkspaceTreeNode[] {
  // A search or deep link can skip several levels of the lazy folder tree.
  const known = { ...entriesByPath };
  let child = currentPath;
  while (child.startsWith("/workspace/")) {
    const parent = child.slice(0, child.lastIndexOf("/"));
    const siblings = known[parent] ?? [];
    if (!siblings.some((entry) => entry.path === child)) {
      known[parent] = [...siblings, { name: child.slice(parent.length + 1), path: child, kind: "directory", size: null, modifiedAt: "" }];
    }
    child = parent;
  }
  const buildNode = (name: string, path: string): WorkspaceTreeNode => ({
    name, path,
    children: (known[path] ?? [])
      .filter((entry) => entry.kind === "directory")
      .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }))
      .map((entry) => buildNode(entry.name, entry.path)),
  });
  return [buildNode("workspace", "/workspace")];
}

function WorkspaceHeader({ children }: { children?: ReactNode }) {
  const { t } = useTranslation();
  return (
    <header className="flex min-h-12 shrink-0 flex-wrap items-center justify-between gap-2 border-b bg-card px-(--page-padding) py-2">
      <h1 className="text-[16px] font-semibold">{t("Workspace")}</h1>
      {children}
    </header>
  );
}

// The app sidebar and the folder tree can each change the available width.
function useWidthBelow(threshold: number) {
  const container = useRef<HTMLDivElement>(null);
  const [below, setBelow] = useState(false);
  useEffect(() => {
    const element = container.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => setBelow(entry.contentRect.width < threshold));
    observer.observe(element);
    return () => observer.disconnect();
  }, [threshold]);
  return [container, below] as const;
}

export default function SandboxPage() {
  const threadId = "@personal";
  const [params, setParams] = useSearchParams();
  const requestedFile = useRef<string | null>(null);
  const [checked, setChecked] = useState<Set<string> | null>(null);
  const { t } = useTranslation();
  const [currentPath, setCurrentPath] = useState("/workspace");
  const [entriesByPath, setEntriesByPath] = useState<Record<string, WorkspaceEntry[]>>({});
  const [selectedEntry, setSelectedEntry] = useState<WorkspaceEntry | null>(null);
  const [editing, setEditing] = useState(false);
  const editorDirtyRef = useRef(false);
  const [pendingAction, setPendingAction] = useState<(() => void) | null>(null);
  const [fileAction, setFileAction] = useState<{ entries: WorkspaceEntry[]; action: "rename" | "delete" } | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const previewPanel = useRef<PanelImperativeHandle>(null);
  const previewContainer = useRef<HTMLDivElement>(null);
  const returnFocus = useRef<HTMLElement>(null);
  const [dockerEnabled, setDockerEnabled] = useState(false);
  const [workspace, narrow] = useWidthBelow(640);
  const [browser, modalPreview] = useWidthBelow(960);
  const [collapsed, setCollapsed] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const navOpen = narrow ? mobileNavOpen : !collapsed;
  const previewOpen = selectedEntry !== null && !modalPreview;
  const refresh = () => setRevision((value) => value + 1);
  const { fileInput, folderInput, onFiles, dropProps, dragging, uploading, uploadError, progress } = useWorkspaceUpload(currentPath, refresh);
  const searchButton = useRef<HTMLButtonElement>(null);
  const navButtonLabel = t(navOpen ? "Collapse sidebar" : "Expand sidebar");

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    void listSandboxWorkspace(threadId, currentPath, controller.signal).then((response) => {
      if (controller.signal.aborted) return;
      setDockerEnabled(response.docker_runtime_enabled === true);
      const entries: WorkspaceEntry[] = response.entries.map((entry) => ({
        name: entry.name, path: entry.path, kind: entry.kind,
        size: entry.size, modifiedAt: entry.modified_at, fileType: entry.file_type ?? undefined,
      }));
      setEntriesByPath((previous) => ({ ...previous, [currentPath]: entries }));
      setChecked((previous) => previous && new Set(entries.filter((item) => previous.has(item.path)).map((item) => item.path)));
      const requested = requestedFile.current;
      if (requested && requested.slice(0, requested.lastIndexOf("/")) === currentPath) {
        const match = entries.find((entry) => entry.kind === "file" && entry.path === requested);
        requestedFile.current = null;
        if (match) setSelectedEntry(match);
        else toast.error(i18n.t("File not found"));
      }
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
      if (previewOpen) previewPanel.current?.resize(expanded ? "100%" : "50%");
      else previewPanel.current?.collapse();
    });
    return () => cancelAnimationFrame(frame);
  }, [previewOpen, expanded]);

  const nodes = useMemo(() => buildTree(entriesByPath, currentPath), [entriesByPath, currentPath]);
  const filter = query.trim().toLocaleLowerCase();
  const entries = useMemo(() => (entriesByPath[currentPath] ?? [])
    .filter((entry) => entry.name.toLocaleLowerCase().includes(filter))
    .sort((left, right) => {
      if (left.kind !== right.kind) return left.kind === "directory" ? -1 : 1;
      return left.name.localeCompare(right.name, undefined, { numeric: true });
    }), [currentPath, entriesByPath, filter]);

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

  function openFolderImmediate(path: string, file: string | null = null) {
    requestedFile.current = file;
    setChecked(null);
    closePreviewImmediate();
    setMobileNavOpen(false);
    setQuery("");
    setSearchOpen(false);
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

  function openResult(path: string, isDirectory: boolean) {
    if (!path.startsWith("/workspace/") || path.length > 4096 || path.includes("\\") ||
        path.slice(1).split("/").some((part) => !part || part === "." || part === ".." || /\p{Cc}/u.test(part))) {
      toast.error(t("Invalid workspace path"));
      return;
    }
    guardUnsavedEdits(() => {
      returnFocus.current = null;
      if (isDirectory) openFolderImmediate(path);
      else openFolderImmediate(path.slice(0, path.lastIndexOf("/")), path);
    });
  }

  const openFromLink = useEffectEvent((path: string) => openResult(path, false));
  useEffect(() => {
    const path = params.get("open");
    if (path === null) return;
    const next = new URLSearchParams(params);
    next.delete("open");
    setParams(next, { replace: true });
    openFromLink(path);
  }, [params, setParams]);

  function requestAction(targets: WorkspaceEntry[], action: "rename" | "delete") {
    const show = () => setFileAction({ entries: targets, action });
    if (targets.some((item) => selectedEntry?.path === item.path)) {
      guardUnsavedEdits(() => { setEditing(false); show(); });
    } else show();
  }

  const selection = checked ? entries.filter((item) => checked.has(item.path)) : [];
  const segments = currentPath.split("/").filter(Boolean);
  const files = (
    <section {...dropProps} inert={previewOpen && expanded} aria-label={t("Workspace files")}
      className="@container/files relative flex h-full min-w-0 flex-col overflow-hidden bg-card">
      {dragging && <div role="status" className="pointer-events-none absolute inset-2 z-20 grid place-items-center rounded-lg border-2 border-dashed border-primary bg-card/95 text-sm font-medium">
        {t("Drop files or folders here")}
      </div>}
      <div className="flex h-12 shrink-0 items-center gap-1.5 border-b px-3">
        <Breadcrumb aria-label={t("Workspace path")} className="min-w-0 flex-1 overflow-x-auto">
          <BreadcrumbList className="w-max flex-nowrap gap-1">
            {segments.map((segment, index) => {
              const path = "/" + segments.slice(0, index + 1).join("/");
              const label = index === 0 ? t("All files") : segment;
              return (
                <Fragment key={path}>
                  {index > 0 && <BreadcrumbSeparator className="text-muted-foreground/60">/</BreadcrumbSeparator>}
                  <BreadcrumbItem className="max-w-52">
                    {index === segments.length - 1 ? (
                      <BreadcrumbPage title={label} className="truncate font-medium">{label}</BreadcrumbPage>
                    ) : (
                      <BreadcrumbLink render={
                        <Button type="button" variant="ghost" title={label} className="min-w-0 shrink px-1 text-muted-foreground"
                          onClick={() => openFolder(path)} />
                      }>
                        <span className="truncate">{label}</span>
                      </BreadcrumbLink>
                    )}
                  </BreadcrumbItem>
                </Fragment>
              );
            })}
          </BreadcrumbList>
        </Breadcrumb>
        {!loading && !error && (
          <span className="mr-1 hidden shrink-0 text-xs text-muted-foreground tabular-nums @min-[430px]/files:inline">
            {t("{{count}} items", { count: entries.length, defaultValue_one: "{{count}} item" })}
          </span>
        )}
        <Button variant={checked ? "secondary" : "outline"} size="icon-xs" aria-pressed={Boolean(checked)}
          aria-label={t("Select items")} title={t("Select items")} disabled={loading || !!error}
          onClick={() => setChecked(checked ? null : new Set())}>
          <ListChecks className="size-3.5" />
        </Button>
        <Button variant="outline" size="icon-xs" title={t("Upload folder")} aria-label={t("Upload folder")}
          disabled={uploading} onClick={() => folderInput.current?.click()}>
          <FolderUp className="size-3.5" />
        </Button>
        <Button variant="outline" size="icon-xs" title={t("Upload files")} aria-label={t("Upload files")}
          disabled={uploading} onClick={() => fileInput.current?.click()}>
          {uploading ? <Spinner /> : <Upload className="size-3.5" />}
        </Button>
        <Button variant="outline" size="icon-xs" title={t("Refresh workspace")} disabled={loading}
          aria-label={t("Refresh workspace")} onClick={() => setRevision((value) => value + 1)}>
          <RefreshCw className={cn("size-3.5", loading && "animate-spin motion-reduce:animate-none")} />
        </Button>
      </div>
      {checked && (
        <div className="flex h-11 shrink-0 items-center gap-2 border-b bg-muted/50 px-3">
          <span className="mr-auto text-xs tabular-nums">
            {t("{{selected}} of {{total}} row(s) selected", { selected: selection.length, total: entries.length })}
          </span>
          <Button variant="ghost" size="sm" onClick={() => setChecked(null)}>{t("Cancel")}</Button>
          <Button variant="destructive" size="sm" disabled={!selection.length || loading || !!error}
            onClick={() => requestAction(selection, "delete")}><Trash2 />{t("Delete")}</Button>
        </div>
      )}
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
              entries={entries}
              checked={checked}
              onCheck={setChecked}
              selectedPath={selectedEntry?.path ?? null}
              isFiltered={Boolean(filter)}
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
                } else requestAction([entry], action);
              }}
            />}
      </div>
    </section>
  );

  return (
    <div ref={workspace} className="@container flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden bg-background text-foreground">
      <WorkspaceHeader>
        <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
          <NewFolder parent={currentPath} parentName={segments.length === 1 ? t("All files") : segments.at(-1)!}
            disabled={loading || !!error} onCreated={() => { setQuery(""); refresh(); }} />
          {dockerEnabled && <DockerRuntime />}
          <Button
            variant="outline"
            aria-controls="workspace-navigation"
            aria-expanded={navOpen}
            aria-label={navButtonLabel}
            title={navButtonLabel}
            className="rounded-md px-2 @min-[560px]:px-3"
            onClick={() => narrow ? setMobileNavOpen(!mobileNavOpen) : setCollapsed(!collapsed)}
          >
            <PanelLeft />
            <span className="hidden @min-[560px]:inline">{navButtonLabel}</span>
          </Button>
          <Button
            ref={searchButton}
            variant="outline"
            size="icon"
            aria-label={t(searchOpen ? "Close search" : "Filter this folder")}
            title={t(searchOpen ? "Close search" : "Filter this folder")}
            aria-expanded={searchOpen}
            onClick={() => { setSearchOpen(!searchOpen); setMobileNavOpen(false); setQuery(""); }}
          >
            {searchOpen ? <X /> : <ListFilter />}
          </Button>
          <WorkspaceSearch onOpen={openResult} />
        </div>
        {searchOpen && (
          <Input
            autoFocus
            value={query}
            onChange={(event) => { setQuery(event.target.value); setChecked(null); }}
            aria-label={t("Filter this folder")}
            placeholder={t("Filter this folder")}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.stopPropagation();
                setQuery("");
                setSearchOpen(false);
                searchButton.current?.focus();
              }
            }}
          />
        )}
      </WorkspaceHeader>
      <Input
        ref={fileInput}
        type="file"
        multiple
        className="hidden"
        aria-label={t("Add document")}
        onChange={(event) => {
          onFiles(event.target.files, false);
          event.target.value = "";
          setMobileNavOpen(false);
        }}
      />
      <Input ref={folderInput} type="file" multiple {...{ webkitdirectory: "" }} className="hidden"
        aria-label={t("Choose folder to upload")} onChange={(event) => {
          onFiles(event.target.files, true);
          event.target.value = "";
          setMobileNavOpen(false);
        }} />
      {progress && <div role="status" className="flex items-center gap-2 border-b px-4 py-2 text-xs text-muted-foreground">
        <Spinner />{progress}
      </div>}
      {uploadError && (
        <p role="alert" className="m-3 rounded-md bg-destructive-muted px-3 py-2 text-sm wrap-anywhere text-destructive">
          {uploadError}
        </p>
      )}
      <section aria-label={t("Workspace")} className="relative flex min-h-0 min-w-0 flex-1 overflow-hidden">
        <aside
          id="workspace-navigation"
          aria-label={t("Workspace sidebar")}
          aria-hidden={!navOpen}
          inert={!navOpen}
          className={cn(
            "shrink-0 overflow-hidden bg-card transition-[width] duration-200 motion-reduce:transition-none",
            narrow ? "absolute inset-y-0 left-0 z-10 w-full" : "w-[216px] lg:w-[clamp(240px,15vw,280px)]",
            !navOpen && "w-0 lg:w-0",
          )}
        >
          <WorkspaceTree
            nodes={nodes}
            currentPath={currentPath}
            onSelect={openFolder}
            onUpload={() => fileInput.current?.click()}
            isUploading={uploading}
          />
        </aside>
        <div ref={browser} inert={narrow && navOpen} className="min-h-0 min-w-0 flex-1">
          <ResizablePanelGroup orientation="horizontal">
            <ResizablePanel id="sandbox-files" defaultSize="100%" minSize={modalPreview || expanded ? "0%" : "320px"}>
              {files}
            </ResizablePanel>
            <ResizableHandle aria-label={t("Resize preview")} disabled={!previewOpen || expanded}
              className={previewOpen && !expanded ? "hover:bg-primary focus-visible:bg-primary" : "hidden"} />
            <ResizablePanel id="sandbox-preview" panelRef={previewPanel} defaultSize="0%" collapsedSize="0%"
              minSize={modalPreview ? "0%" : "280px"} maxSize={expanded ? "100%" : "70%"} collapsible={!previewOpen}>
              <div ref={previewContainer} className="relative h-full min-w-0 overflow-hidden bg-card" />
            </ResizablePanel>
          </ResizablePanelGroup>
        </div>
        <WorkspacePreview
          modal={modalPreview}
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
        {fileAction && <WorkspaceFileDialog
          threadId={threadId} entries={fileAction.entries} action={fileAction.action}
          onClose={() => setFileAction(null)} onComplete={(completed, path, partial) => {
            if (selectedEntry && completed.some((item) => item.path === selectedEntry.path)) {
              if (path) {
                setSelectedEntry({ ...selectedEntry, path, name: path.split("/").at(-1)!, fileType: undefined });
                setEditing(false);
                editorDirtyRef.current = false;
              } else closePreviewImmediate();
            }
            if (!partial) setFileAction(null);
            setChecked(null);
            if (completed.some((item) => item.kind === "directory")) {
              setEntriesByPath((previous) => Object.fromEntries(Object.entries(previous).filter(([key]) =>
                !completed.some((item) => key === item.path || key.startsWith(item.path + "/")))));
            }
            refresh();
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
