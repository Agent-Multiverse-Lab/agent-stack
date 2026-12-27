import { cn } from "cn";
import { type CSSProperties, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import {
  Gauge,
  ChevronDown,
  ArrowLeft,
  CheckCircle2,
  Circle,
  Download,
  Folders,
  Loader2,
  Maximize2,
  Minimize2,
  PanelRight,
  RefreshCw,
  Search,
  X,
} from "lucide-react";

import folderIcon from "@/assets/folder.svg";
import { FileTypeIcon } from "@/components/common/FileTypeIcon";

import { toast } from "sonner";
import type { ThreadMessageAttachmentResponse } from "@/api/attachment";
import { searchMentionFiles } from "@/api/mention-search";
import { Attachment } from "@/pages/chat/components/Attachment";
import { SaveWorkspaceCopy } from "@/pages/chat/components/SaveWorkspaceCopy";
import { AgentAvatar } from "@/components/common/AgentAvatar";
import {
  downloadSandboxFile,
  listSandboxWorkspace,
  readSandboxFile,
} from "@/api/sandbox";
import {
  createImageObjectUrl,
  FileContentViewer,
  isImagePath,
} from "@/components/common/file-content-viewer";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { sessionStatus, type Cooperation } from "@/pages/chat/hooks/useCooperation";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/spinner";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useTranslation } from "@/i18n";
import {
  buildArtifactItems,
  downloadFileBlob,
  extractArtifactsFromMessages,
  formatArtifactSize,
  type PresentedArtifact,
} from "@/pages/chat/artifacts";
import type { ChatMessage } from "@/pages/chat/types";

export type ChatSidebarTab = "state" | "files";

interface TodoItem {
  content: string;
  status: "pending" | "in_progress" | "completed";
}

interface WorkspaceEntryItem {
  name: string;
  path: string;
  kind: "directory" | "file";
  size: number | null;
}

interface ChatWorkspaceSidebarProps {
  open: boolean;
  tab: ChatSidebarTab;
  onTabChange: (tab: ChatSidebarTab) => void;
  onClose: () => void;
  threadId?: string;
  agentId?: string;
  modelId?: string;
  runId: string | null;
  runStatus: string | null;
  statusLabel: string;
  statusDotClass: string;
  active: boolean;
  messages: ChatMessage[];
  cooperation?: Cooperation;
  contextUsage?: ReactNode;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null;

const isAttachment = (
  value: unknown,
): value is ThreadMessageAttachmentResponse =>
  isRecord(value) && typeof value.file_id === "string";

function extractLatestTodos(messages: ChatMessage[]): TodoItem[] {
  let latest: TodoItem[] = [];
  for (const message of messages) {
    const event = isRecord(message.payload.event) ? message.payload.event : {};
    const state = isRecord(event.agent_state) ? event.agent_state : {};
    if (!Array.isArray(state.agent_todo)) continue;
    const parsed = state.agent_todo.filter(
      (item): item is TodoItem =>
        isRecord(item) &&
        typeof item.content === "string" &&
        (item.status === "pending" ||
          item.status === "in_progress" ||
          item.status === "completed"),
    );
    latest = parsed;
  }
  return latest;
}

function extractAgentSessionAttachments(
  messages: ChatMessage[],
): ThreadMessageAttachmentResponse[] {
  const seen = new Set<string>();
  const list: ThreadMessageAttachmentResponse[] = [];
  for (const message of messages) {
    const event = isRecord(message.payload.event) ? message.payload.event : {};
    if (!Array.isArray(event.attachments)) continue;
    for (const item of event.attachments) {
      if (!isAttachment(item) || seen.has(item.file_id)) continue;
      seen.add(item.file_id);
      list.push(item);
    }
  }
  return list;
}

function StateSection({ title, count, children }: {
  title: string;
  count?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Collapsible defaultOpen className="shrink-0">
      <CollapsibleTrigger
        render={<Button variant="ghost" size="sm" />}
        className="group/section h-7 w-full justify-start gap-1 p-0 text-[13px] font-medium hover:bg-transparent hover:text-primary aria-expanded:bg-transparent"
      >
        {title}
        <ChevronDown className="size-3.5 text-muted-foreground transition-transform group-aria-[expanded=false]/section:-rotate-90 motion-reduce:transition-none" />
        <span className="ml-auto text-xs font-normal text-muted-foreground tabular-nums">{count}</span>
      </CollapsibleTrigger>
      <CollapsibleContent className="pt-1">{children}</CollapsibleContent>
    </Collapsible>
  );
}

export function ChatWorkspaceSidebar({
  open,
  tab,
  onTabChange,
  onClose,
  threadId,
  agentId,
  modelId,
  runId,
  statusLabel,
  statusDotClass,
  active,
  messages,
  cooperation,
  contextUsage,
}: ChatWorkspaceSidebarProps) {
  const { t } = useTranslation();
  const [maximized, setMaximized] = useState(false);
  const [fileWidth, setFileWidth] = useState(50);
  const panel = useRef<HTMLElement>(null);
  const [available, setAvailable] = useState(0);
  const resizable = open && tab === "files" && !maximized;

  // Measure the split view, not the viewport. The left rail can resize independently.
  useEffect(() => {
    const host = panel.current?.parentElement;
    if (!resizable || !host || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => setAvailable(entry.contentRect.width));
    observer.observe(host);
    return () => observer.disconnect();
  }, [resizable]);

  const minimum = available > 768 ? Math.max(25, (320 / available) * 100) : 25;
  const maximum = available > 768 ? Math.min(75, 100 - (350 / available) * 100) : 75;
  const clampWidth = (value: number) => Math.min(maximum, Math.max(minimum, value));
  const percent = clampWidth(fileWidth);
  const [currentPath, setCurrentPath] = useState("/workspace");
  const [entries, setEntries] = useState<WorkspaceEntryItem[]>([]);
  const [loadingFiles, setLoadingFiles] = useState(false);
  const [filesError, setFilesError] = useState("");
  const [revision, setRevision] = useState(0);
  const [searchOpen, setSearchOpen] = useState(false);
  const [query, setQuery] = useState("");
  const search = searchOpen ? query.trim() : "";
  const [previewFile, setPreviewFile] = useState<{
    name: string;
    path: string;
    content: string;
    imageUrl?: string;
    loading: boolean;
    error: string;
    truncated: boolean;
  } | null>(null);

  useEffect(() => {
    setMaximized(false);
    setCurrentPath("/workspace");
    setEntries([]);
    setFilesError("");
    setPreviewFile(null);
    setQuery("");
    setSearchOpen(false);
  }, [threadId]);

  useEffect(() => {
    const refresh = () => setRevision((previous) => previous + 1);
    window.addEventListener("workspace-files-updated", refresh);
    return () => window.removeEventListener("workspace-files-updated", refresh);
  }, []);

  useEffect(() => {
    if (!open || tab !== "files" || !threadId) return;
    const controller = new AbortController();
    const { signal } = controller;
    setLoadingFiles(true);
    setFilesError("");

    async function load(id: string) {
      try {
        const items: WorkspaceEntryItem[] = search
          ? (await searchMentionFiles(search, id, signal)).map((entry) => ({
              name: entry.name,
              path: entry.path.replace(/\/$/, ""),
              kind: entry.is_dir ? "directory" : "file",
              size: null,
            }))
          : (await listSandboxWorkspace(id, currentPath)).entries;
        if (!signal.aborted) setEntries(items);
      } catch (err) {
        if (!signal.aborted) {
          setFilesError(err instanceof Error ? err.message : t("Request failed"));
        }
      } finally {
        if (!signal.aborted) setLoadingFiles(false);
      }
    }

    const timer = window.setTimeout(() => void load(threadId), search ? 250 : 0);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [currentPath, open, revision, search, tab, threadId, t]);

  useEffect(() => {
    if (!open || tab !== "files" || !previewFile?.path || !threadId) {
      if (!open || tab !== "files") {
        setPreviewFile((current) =>
          current && (current.imageUrl !== undefined || !current.loading || current.error)
            ? { ...current, imageUrl: undefined, loading: true, error: "" }
            : current,
        );
      }
      return;
    }
    let mounted = true;
    let objectUrl = "";
    const targetPath = previewFile.path;
    setPreviewFile((current) =>
      current &&
      current.path === targetPath &&
      (current.imageUrl !== undefined || !current.loading || current.error)
        ? { ...current, imageUrl: undefined, loading: true, error: "" }
        : current,
    );
    if (isImagePath(targetPath) && !/\.svg$/i.test(targetPath)) {
      void Promise.resolve(downloadSandboxFile(threadId, targetPath))
        .then((blob) => {
          if (!mounted) return;
          objectUrl = createImageObjectUrl(blob, targetPath);
          setPreviewFile((current) =>
            current && current.path === targetPath
              ? {
                  ...current,
                  content: "",
                  imageUrl: objectUrl,
                  loading: false,
                  error: "",
                  truncated: false,
                }
              : current,
          );
        })
        .catch((caught: unknown) => {
          if (!mounted) return;
          setPreviewFile((current) =>
            current && current.path === targetPath
              ? {
                  ...current,
                  content: "",
                  imageUrl: undefined,
                  loading: false,
                  error:
                    caught instanceof Error
                      ? caught.message
                      : t("Unable to preview file"),
                  truncated: false,
                }
              : current,
          );
        });
    } else {
      void Promise.resolve(readSandboxFile(threadId, targetPath))
        .then((response) => {
          if (!mounted) return;
          setPreviewFile((current) =>
            current && current.path === targetPath
              ? {
                  ...current,
                  content: response.content,
                  imageUrl: undefined,
                  loading: false,
                  error: "",
                  truncated: response.truncated,
                }
              : current,
          );
        })
        .catch((caught: unknown) => {
          if (!mounted) return;
          setPreviewFile((current) =>
            current && current.path === targetPath
              ? {
                  ...current,
                  content: "",
                  imageUrl: undefined,
                  loading: false,
                  error:
                    caught instanceof Error
                      ? caught.message
                      : t("Unable to preview file"),
                  truncated: false,
                }
              : current,
          );
        });
    }
    return () => {
      mounted = false;
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [open, tab, previewFile?.path, threadId, t]);

  const todos = useMemo(() => extractLatestTodos(messages), [messages]);
  const completedTodos = useMemo(
    () => todos.filter((item) => item.status === "completed").length,
    [todos],
  );
  const todoProgressPercent =
    todos.length > 0 ? Math.round((completedTodos / todos.length) * 100) : 0;

  const artifacts = useMemo(
    () => buildArtifactItems(extractArtifactsFromMessages(messages, threadId)),
    [messages, threadId],
  );
  const agentSessionAttachments = useMemo(
    () => extractAgentSessionAttachments(messages),
    [messages],
  );

  if (!open) return null;

  const openFilePreview = (name: string, path: string) => {
    onTabChange("files");
    setPreviewFile({
      name,
      path,
      content: "",
      loading: true,
      error: "",
      truncated: false,
    });
  };

  const handleDownloadFile = async (path: string, name: string) => {
    if (!threadId) return;
    try {
      const blob = await downloadSandboxFile(threadId, path);
      downloadFileBlob(blob, name);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t("Request failed"));
    }
  };

  const handleArtifactClick = (artifact: PresentedArtifact) => {
    if (artifact.status !== "generated") return;
    openFilePreview(artifact.name, artifact.path);
  };

  return (
    <aside
      ref={panel}
      style={resizable ? { "--files-width": `${percent}%` } as CSSProperties : undefined}
      aria-label={t("Workspace sidebar")}
      id="chat-workspace-panel"
      onKeyDown={(event) => {
        if (event.key !== "Escape" || event.defaultPrevented || event.nativeEvent.isComposing) return;
        if (searchOpen && tab === "files" && !previewFile) {
          setQuery("");
          setSearchOpen(false);
        } else {
          onClose();
        }
      }}
      className={cn(
        "z-20 flex min-h-0 min-w-0 shrink-0 flex-col bg-card text-card-foreground",
        maximized
          ? "absolute inset-0"
          : tab === "state"
            ? "absolute top-12 right-2 max-h-[calc(100%-3.5rem)] w-[min(340px,calc(100%-1.5rem))] overflow-hidden rounded-[10px] border shadow-lg @min-[1060px]/workspace:shadow-none"
            : "relative h-full w-(--files-width) border-l @max-[769px]/workspace:absolute @max-[769px]/workspace:inset-0 @max-[769px]/workspace:w-full",
      )}
    >
      {resizable && (
        <div
          role="separator"
          aria-label={t("Resize preview")}
          aria-orientation="vertical"
          aria-controls="chat-workspace-panel"
          aria-valuemin={Math.round(minimum)}
          aria-valuemax={Math.round(maximum)}
          aria-valuenow={Math.round(percent)}
          tabIndex={0}
          className="absolute top-1/2 left-0 z-10 flex h-12 w-4 -translate-x-1/2 -translate-y-1/2 cursor-col-resize touch-none items-center justify-center rounded-sm text-muted-foreground/50 outline-none hover:text-primary focus-visible:text-primary focus-visible:ring-2 focus-visible:ring-ring @max-[769px]/workspace:hidden"
          onDoubleClick={() => setFileWidth(50)}
          onKeyDown={(event) => {
            const widths: Record<string, number> = {
              ArrowLeft: percent + 5, ArrowRight: percent - 5, Home: minimum, End: maximum,
            };
            if (!Object.hasOwn(widths, event.key)) return;
            event.preventDefault();
            setFileWidth(clampWidth(widths[event.key]));
          }}
          onPointerDown={(event) => {
            if (event.button === 0) event.currentTarget.setPointerCapture(event.pointerId);
          }}
          onPointerMove={(event) => {
            if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
            const rect = panel.current?.parentElement?.getBoundingClientRect();
            if (rect?.width) setFileWidth(clampWidth((rect.right - event.clientX) / rect.width * 100));
          }}
        >
          <span className="h-8 w-1 rounded-full bg-current" />
        </div>
      )}
      <Tabs
        value={tab}
        onValueChange={(value) => onTabChange(value as ChatSidebarTab)}
        className="flex min-h-0 flex-1 flex-col gap-0"
      >
        <div className={cn(
          "flex shrink-0 items-center justify-between gap-2 px-3",
          tab === "state" ? "pt-2.5" : "h-10 border-b bg-muted",
        )}>
          <TabsList className="h-8 min-w-0 gap-1">
            <TabsTrigger
              value="state"
              className="h-7 gap-1.5 rounded-md px-2.5 text-xs font-medium"
            >
              <Gauge className="size-4" />
              <span>{t("Agent state")}</span>
            </TabsTrigger>
            <TabsTrigger
              value="files"
              className="h-7 gap-1.5 rounded-md px-2.5 text-xs font-medium"
            >
              <Folders className="size-4" />
              <span className="max-sm:sr-only">{t("Workspace files")}</span>
            </TabsTrigger>
          </TabsList>

          <div className="flex shrink-0 items-center gap-1">
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label={t(
                maximized ? "Restore preview width" : "Expand preview",
              )}
              title={t(maximized ? "Restore preview width" : "Expand preview")}
              onClick={() => setMaximized((current) => !current)}
            >
              {maximized ? (
                <Minimize2 className="size-4" />
              ) : (
                <Maximize2 className="size-4" />
              )}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label={t("Close workspace")}
              title={t("Close workspace")}
              onClick={onClose}
            >
              <PanelRight className="size-4" />
            </Button>
          </div>
        </div>

        <TabsContent
          value="state"
          className="flex min-h-0 flex-auto flex-col gap-3 overflow-y-auto overscroll-contain px-3.5 pt-2 pb-3.5"
        >
          <div className="flex shrink-0 items-center gap-2.5">
            <AgentAvatar seed={agentId || t("Agent")} />
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-medium" title={agentId}>{agentId || t("Agent")}</div>
              {modelId && <div className="truncate text-xs text-muted-foreground" title={modelId}>{modelId}</div>}
            </div>
            <span className="flex items-center gap-1.5 text-xs text-muted-foreground" role="status">
              <span aria-hidden className={cn("size-1.5 rounded-full", statusDotClass)} />
              {statusLabel}
            </span>
          </div>
          {contextUsage}
          {runId && (
            <div className="flex shrink-0 items-center justify-between gap-2 text-xs text-muted-foreground">
              <span className="shrink-0">{t("Run ID")}</span>
              <span className="truncate font-mono" title={runId}>{runId}</span>
            </div>
          )}
          {todos.length ? (
            <StateSection title={t("Execution process")} count={completedTodos + "/" + todos.length}>
              <div
                role="progressbar"
                aria-label={t("Task progress")}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={todoProgressPercent}
                className="mb-2 h-1 overflow-hidden rounded-full bg-secondary"
              >
                <div className="h-full rounded-full bg-primary motion-safe:transition-[width]" style={{ width: todoProgressPercent + "%" }} />
              </div>
              <ul className="grid gap-1.5">
                {todos.map((todo, index) => (
                  <li key={index} className="flex items-start gap-2 text-[13px]">
                    {todo.status === "completed" ? (
                      <CheckCircle2 className="mt-1 size-3.5 shrink-0 text-success" />
                    ) : todo.status === "in_progress" ? (
                      <Loader2 className="mt-1 size-3.5 shrink-0 animate-spin text-primary motion-reduce:animate-none" />
                    ) : (
                      <Circle className="mt-1 size-3.5 shrink-0 text-muted-foreground" />
                    )}
                    <span className={cn("wrap-anywhere", todo.status === "completed" && "text-muted-foreground line-through")}>
                      {todo.content}
                    </span>
                  </li>
                ))}
              </ul>
            </StateSection>
          ) : (
            <p className="text-xs text-muted-foreground">{t(active ? "Working" : "No active tasks")}</p>
          )}
          {agentSessionAttachments.length > 0 && (
            <StateSection title={t("Attachments and files")} count={agentSessionAttachments.length}>
              <ul className="grid gap-1.5">
                {agentSessionAttachments.map((file) => (
                  <Attachment key={file.file_id} attachment={file} fullWidth />
                ))}
              </ul>
            </StateSection>
          )}
          {artifacts.length > 0 && (
            <StateSection title={t("Artifacts")} count={artifacts.length}>
              {artifacts.map((artifact) => (
                <Button
                  key={artifact.path}
                  variant="ghost"
                  disabled={artifact.status !== "generated"}
                  onClick={() => handleArtifactClick(artifact)}
                  title={artifact.path}
                  className="w-full justify-start gap-2 px-1.5 text-[13px]"
                >
                  <FileTypeIcon name={artifact.name} className="size-4" />
                  <span className="min-w-0 flex-1 truncate text-left">{artifact.name}</span>
                  {artifact.status !== "generated" && (
                    <span className="text-xs text-muted-foreground">{t(artifact.status === "failed" ? "Failed" : "In progress")}</span>
                  )}
                </Button>
              ))}
            </StateSection>
          )}
          {cooperation && (cooperation.otherSessions.length > 0 || cooperation.error) && (
            <StateSection title={t("Collaboration")} count={cooperation.otherSessions.length}>
              {cooperation.error && (
                <p role="alert" className="text-xs text-destructive">
                  {cooperation.error}
                  <Button variant="link" size="sm" onClick={cooperation.refresh}>{t("Retry")}</Button>
                </p>
              )}
              {cooperation.otherSessions.map((child) => (
                <Button
                  key={child.thread_id}
                  variant="ghost"
                  title={child.path}
                  className="w-full justify-start px-1.5 text-[13px]"
                  onClick={() => { onClose(); cooperation.open(child.thread_id); }}
                >
                  <AgentAvatar seed={child.name} className="size-5 rounded-md" />
                  <span className="min-w-0 flex-1 truncate text-left">{child.name}</span>
                  <span className="max-w-1/2 truncate text-xs text-muted-foreground">{t(sessionStatus(child))}</span>
                </Button>
              ))}
            </StateSection>
          )}
        </TabsContent>

        <TabsContent
          value="files"
          className="flex min-h-0 flex-1 flex-col gap-2 overflow-hidden px-2 pb-2 [&_[data-slot=card]]:border-0"
        >
          {previewFile ? (
            <Card
              size="sm"
              className="flex min-h-0 flex-1 flex-col gap-0 overflow-hidden py-0 [--card-spacing:--spacing(3)]"
            >
              <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border py-2.5">
                <div className="flex min-w-0 items-center gap-1.5">
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    aria-label={t("Back to list")}
                    onClick={() => setPreviewFile(null)}
                  >
                    <ArrowLeft className="size-4" />
                  </Button>
                  <div className="min-w-0">
                    <CardTitle className="truncate text-xs">
                      {previewFile.name}
                    </CardTitle>
                    <CardDescription className="truncate font-mono text-[11px]">
                      {previewFile.path}
                    </CardDescription>
                  </div>
                </div>
                <CardAction className="flex items-center">
                  {threadId && (
                    <SaveWorkspaceCopy
                      threadId={threadId}
                      source={{ path: previewFile.path }}
                      name={previewFile.name}
                    />
                  )}
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    aria-label={t("Download")}
                    title={t("Download")}
                    onClick={() =>
                      void handleDownloadFile(
                        previewFile.path,
                        previewFile.name,
                      )
                    }
                  >
                    <Download className="size-4" />
                  </Button>
                </CardAction>
              </CardHeader>
              <CardContent className="min-h-0 flex-1 overflow-auto p-0">
                <FileContentViewer
                  path={previewFile.path}
                  content={previewFile.content}
                  imageUrl={previewFile.imageUrl}
                  loading={previewFile.loading}
                  error={previewFile.error}
                  truncated={previewFile.truncated}
                />
              </CardContent>
            </Card>
          ) : (
            <>
              <Card
                size="sm"
                className="shrink-0 gap-2 py-2.5 [--card-spacing:--spacing(3)]"
              >
                <CardContent className="flex flex-col gap-2">
                  <div className="flex items-center justify-between gap-1.5">
                    <div className="flex min-w-0 items-center gap-1.5">
                      {!search && currentPath !== "/workspace" && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon-sm"
                          aria-label={t("Go to parent folder")}
                          onClick={() =>
                            setCurrentPath(
                              currentPath.slice(
                                0,
                                currentPath.lastIndexOf("/"),
                              ) || "/workspace",
                            )
                          }
                        >
                          <ArrowLeft className="size-3.5" />
                        </Button>
                      )}
                      <span className="truncate font-mono text-xs font-medium text-foreground">
                        {search ? "/workspace" : currentPath}
                      </span>
                    </div>

                    <div className="flex shrink-0 items-center gap-1">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-sm"
                        disabled={!threadId}
                        aria-label={t(
                          searchOpen ? "Close search" : "Search workspace files",
                        )}
                        onClick={() => {
                          setSearchOpen((current) => !current);
                          setQuery("");
                        }}
                      >
                        {searchOpen ? (
                          <X className="size-3.5" />
                        ) : (
                          <Search className="size-3.5" />
                        )}
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-sm"
                        disabled={!threadId || loadingFiles}
                        aria-label={t("Refresh workspace")}
                        onClick={() => setRevision((value) => value + 1)}
                      >
                        <RefreshCw
                          className={`size-3.5 ${
                            loadingFiles
                              ? "animate-spin motion-reduce:animate-none"
                              : ""
                          }`}
                        />
                      </Button>
                    </div>
                  </div>

                  {searchOpen && (
                    <Input
                      autoFocus
                      value={query}
                      onChange={(event) => setQuery(event.target.value)}
                      placeholder={t("Search workspace files")}
                      aria-label={t("Search workspace files")}
                      maxLength={256}
                      className="h-7 text-xs"
                    />
                  )}
                </CardContent>
              </Card>

              <div className="min-h-0 flex-1 overflow-y-auto">
                {!threadId ? (
                  <Card size="sm" className="[--card-spacing:--spacing(4)]">
                    <CardContent className="py-6 text-center text-xs text-muted-foreground">
                      {t("Start a session to view workspace files")}
                    </CardContent>
                  </Card>
                ) : loadingFiles ? (
                  <Card size="sm" className="[--card-spacing:--spacing(4)]">
                    <CardContent
                      role="status"
                      aria-label={t("Loading...")}
                      className="grid h-36 place-items-center"
                    >
                      <Spinner />
                    </CardContent>
                  </Card>
                ) : filesError ? (
                  <Card size="sm" className="[--card-spacing:--spacing(4)]">
                    <CardContent
                      role="alert"
                      className="py-4 text-center text-xs text-destructive"
                    >
                      {filesError}
                    </CardContent>
                  </Card>
                ) : entries.length === 0 ? (
                  <Card size="sm" className="[--card-spacing:--spacing(4)]">
                    <CardContent className="py-6 text-center text-xs text-muted-foreground">
                      {query.trim()
                        ? t("No matching files")
                        : t("This folder is empty")}
                    </CardContent>
                  </Card>
                ) : (
                  <div className="flex flex-col gap-0.5">
                    {entries.map((entry) => (
                      <Card
                        key={entry.path}
                        size="sm"
                        className="group py-1.5 [--card-spacing:--spacing(2)] hover:bg-accent"
                      >
                        <CardContent className="flex items-center justify-between gap-2">
                          <Button
                            type="button"
                            variant="ghost"
                            onClick={() => {
                              if (entry.kind === "directory") {
                                setCurrentPath(entry.path);
                                setQuery("");
                              } else {
                                openFilePreview(entry.name, entry.path);
                              }
                            }}
                            className="flex h-auto min-w-0 flex-1 items-center justify-start gap-2.5 p-0 text-left text-xs font-normal hover:bg-transparent"
                          >
                            <span className="grid size-6 shrink-0 place-items-center" aria-hidden="true">
                              {entry.kind === "directory" ? (
                                <img src={folderIcon} alt="" className="size-4 shrink-0" />
                              ) : (
                                <FileTypeIcon name={entry.name} className="size-4" />
                              )}
                            </span>
                            <span className="min-w-0 flex-1">
                              <span className="block truncate font-medium text-foreground">
                                {entry.name}
                              </span>
                              <span className="block truncate text-[11px] text-muted-foreground" title={entry.path}>
                                {search ? entry.path : entry.kind === "directory"
                                  ? t("Directory")
                                  : formatArtifactSize(entry.size) || t("Files")}
                              </span>
                            </span>
                          </Button>
                          {entry.kind === "file" && (
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon-sm"
                              aria-label={`${t("Download")} ${entry.name}`}
                              title={t("Download")}
                              onClick={() =>
                                void handleDownloadFile(entry.path, entry.name)
                              }
                              className="size-7 shrink-0"
                            >
                              <Download className="size-3.5" />
                            </Button>
                          )}
                        </CardContent>
                      </Card>
                    ))}
                  </div>
                )}
              </div>
            </>
          )}
        </TabsContent>
      </Tabs>
    </aside>
  );
}
