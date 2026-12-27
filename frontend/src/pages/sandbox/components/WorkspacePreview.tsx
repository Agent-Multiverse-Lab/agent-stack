import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { Download, File, FileImage, FilePenLine, FileText, Maximize2, Minimize2, X } from "lucide-react";
import { toast } from "sonner";

import { downloadSandboxFile, readSandboxFile, updateSandboxFile } from "@/api/sandbox";
import {
  createImageObjectUrl,
  FileContentViewer,
  isImagePath,
  isMarkdownPath,
} from "@/components/common/file-content-viewer";
import { Button } from "@/components/ui/button";
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty";
import { Sheet, SheetClose, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Spinner } from "@/components/ui/spinner";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import i18n, { useTranslation } from "@/i18n";
import { WorkspaceHtmlPreview } from "@/pages/sandbox/components/WorkspaceHtmlPreview";
import WorkspaceImagePreview from "@/pages/sandbox/components/WorkspaceImagePreview";
import type { WorkspaceEntry } from "@/pages/sandbox/types";

const MAX_EDIT_CHARS = 200_000;

const BINARY_EXTENSIONS = new Set([
  "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp", "rtf", "epub",
  "zip", "tar", "gz", "tgz", "bz2", "xz", "7z", "rar", "whl", "jar", "war", "deb", "rpm", "dmg", "iso",
  "mp3", "wav", "ogg", "flac", "aac", "m4a", "wma", "opus",
  "mp4", "mov", "avi", "mkv", "webm", "wmv", "flv", "m4v",
  "parquet", "feather", "arrow", "avro", "orc", "sqlite", "sqlite3", "db", "hdf5", "h5",
  "npy", "npz", "pkl", "pickle", "pt", "pth", "onnx", "safetensors", "bin", "dat",
  "exe", "dll", "so", "dylib", "wasm", "class", "pyc", "pyo", "o", "a",
  "ttf", "otf", "woff", "woff2", "eot",
  "shp", "shx", "dbf", "gpkg", "mbtiles", "laz", "las",
]);

export function isBinaryPath(path: string): boolean {
  const fileName = path.split("/").pop() ?? "";
  const dot = fileName.lastIndexOf(".");
  if (dot <= 0 || dot === fileName.length - 1) return false;
  return BINARY_EXTENSIONS.has(fileName.slice(dot + 1).toLowerCase());
}

export function triggerBlobDownload(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  try {
    downloadUrl(url, filename);
  } finally {
    URL.revokeObjectURL(url);
  }
}

function downloadUrl(url: string, filename: string) {
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  try {
    link.click();
  } finally {
    link.remove();
  }
}

interface WorkspacePreviewProps {
  threadId: string;
  entry: WorkspaceEntry | null;
  container: RefObject<HTMLDivElement | null>;
  expanded: boolean;
  modal: boolean;
  onExpand: () => void;
  onClose: () => void;
  returnFocus: RefObject<HTMLElement | null>;
  editing: boolean;
  onEditingChange: (editing: boolean) => void;
  onSaved: () => void;
  onDirtyChange?: (dirty: boolean) => void;
}

export default function WorkspacePreview({
  threadId, entry, container, expanded, modal, onExpand, onClose, returnFocus,
  editing, onEditingChange, onSaved, onDirtyChange,
}: WorkspacePreviewProps) {
  const { t } = useTranslation();
  const [viewMode, setViewMode] = useState<"preview" | "source">("preview");
  const [file, setFile] = useState({
    loadId: 0,
    path: "",
    editable: false,
    content: "",
    objectUrl: "",
    error: "",
    loading: false,
    truncated: false,
  });
  const [draft, setDraft] = useState("");
  const [savingLoadId, setSavingLoadId] = useState<number | null>(null);
  const [saveError, setSaveError] = useState("");
  const [downloading, setDownloading] = useState(false);
  const generation = useRef(0);
  const objectUrlRef = useRef<string | null>(null);
  const downloadAbortRef = useRef<AbortController | null>(null);
  const onDirtyChangeRef = useRef(onDirtyChange);
  onDirtyChangeRef.current = onDirtyChange;
  const path = entry?.path ?? "";
  const isImage = Boolean(path && (isImagePath(path) || entry?.fileType === "image"));
  const isBinary = Boolean(path && !isImage && isBinaryPath(path));
  const previewPdf = isBinary && /\.pdf$/i.test(path) && navigator.pdfViewerEnabled;
  const isHtml = /\.html?$/i.test(path);

  const revokeCurrentObjectUrl = useCallback(() => {
    if (objectUrlRef.current) {
      URL.revokeObjectURL(objectUrlRef.current);
      objectUrlRef.current = null;
    }
  }, []);

  const abortActiveDownload = useCallback(() => {
    if (downloadAbortRef.current) {
      downloadAbortRef.current.abort();
      downloadAbortRef.current = null;
    }
    setDownloading(false);
  }, []);

  useEffect(() => {
    onDirtyChangeRef.current?.(false);
    abortActiveDownload();
    if (!path) {
      revokeCurrentObjectUrl();
      return () => {
        abortActiveDownload();
      };
    }
    const loadGeneration = ++generation.current;
    const controller = new AbortController();
    revokeCurrentObjectUrl();
    setViewMode("preview");
    setSaveError("");
    setDraft("");

    if (isBinary && !previewPdf) {
      setFile({
        loadId: loadGeneration,
        path,
        editable: false,
        content: "",
        objectUrl: "",
        error: "",
        loading: false,
        truncated: false,
      });
      return () => {
        generation.current += 1;
        controller.abort();
        abortActiveDownload();
      };
    }

    setFile({
      loadId: loadGeneration,
      path,
      editable: editing,
      content: "",
      objectUrl: "",
      error: "",
      loading: true,
      truncated: false,
    });

    if (isImage || previewPdf) {
      void downloadSandboxFile(threadId, path, controller.signal)
        .then(async (blob) => {
          if (previewPdf && await blob.slice(0, 5).text() !== "%PDF-") {
            throw new Error(i18n.t("Unable to preview file"));
          }
          if (controller.signal.aborted || generation.current !== loadGeneration) return;
          const url = previewPdf
            ? URL.createObjectURL(blob.slice(0, blob.size, "application/pdf"))
            : createImageObjectUrl(blob, path);
          objectUrlRef.current = url;
          setFile({
            loadId: loadGeneration,
            path,
            editable: false,
            content: "",
            objectUrl: url,
            error: "",
            loading: false,
            truncated: false,
          });
        })
        .catch((caught: unknown) => {
          if (controller.signal.aborted || generation.current !== loadGeneration) return;
          setFile({
            loadId: loadGeneration,
            path,
            editable: false,
            content: "",
            objectUrl: "",
            error: caught instanceof Error ? caught.message : i18n.t("Request failed"),
            loading: false,
            truncated: false,
          });
        });
      return () => {
        generation.current += 1;
        controller.abort();
        abortActiveDownload();
        revokeCurrentObjectUrl();
      };
    }

    const request = editing
      ? readSandboxFile(threadId, path, true, controller.signal)
      : readSandboxFile(threadId, path, false, controller.signal);
    void request
      .then((response) => {
        if (controller.signal.aborted || generation.current !== loadGeneration) return;
        setFile({
          loadId: loadGeneration,
          path,
          editable: editing,
          content: response.content,
          objectUrl: "",
          error: "",
          loading: false,
          truncated: response.truncated,
        });
        setDraft(response.content.replace(/\r\n/g, "\n"));
      })
      .catch((caught: unknown) => {
        if (controller.signal.aborted || generation.current !== loadGeneration) return;
        setFile({
          loadId: loadGeneration,
          path,
          editable: editing,
          content: "",
          objectUrl: "",
          error: caught instanceof Error ? caught.message : i18n.t("Request failed"),
          loading: false,
          truncated: false,
        });
      });
    return () => {
      generation.current += 1;
      controller.abort();
      abortActiveDownload();
    };
  }, [path, threadId, editing, isImage, isBinary, previewPdf, abortActiveDownload, revokeCurrentObjectUrl]);

  const current = file.path === path && (isImage || isBinary || file.editable === editing);
  const canOpenEditor = !isImage && !isBinary && current && !file.loading && !file.error;
  const tooLargeToEdit = file.truncated || file.content.length > MAX_EDIT_CHARS;
  const canEdit = editing && canOpenEditor && !tooLargeToEdit;
  const saving = savingLoadId !== null && savingLoadId === file.loadId && file.path === path;
  const normalizedOriginal = file.content.replace(/\r\n/g, "\n");
  const isDirty = canEdit && !saving && draft !== normalizedOriginal;

  async function handleDownload() {
    if (!entry || downloading) return;
    if (current && file.objectUrl) {
      downloadUrl(file.objectUrl, entry.name);
      return;
    }
    downloadAbortRef.current?.abort();
    const controller = new AbortController();
    downloadAbortRef.current = controller;
    setDownloading(true);
    try {
      const blob = await downloadSandboxFile(threadId, entry.path, controller.signal);
      if (controller.signal.aborted) return;
      triggerBlobDownload(blob, entry.name);
    } catch (caught) {
      if (!controller.signal.aborted) {
        toast.error(caught instanceof Error ? caught.message : t("Request failed"));
      }
    } finally {
      if (downloadAbortRef.current === controller) {
        downloadAbortRef.current = null;
        setDownloading(false);
      }
    }
  }

  async function save() {
    if (!canEdit || saving) return;
    const savedLoadId = file.loadId;
    setSavingLoadId(savedLoadId);
    setSaveError("");
    onDirtyChange?.(false);
    try {
      await updateSandboxFile(threadId, path, draft, file.content);
      onSaved();
      toast.success(t("Saved"));
      if (generation.current === savedLoadId) onEditingChange(false);
    } catch (caught) {
      if (generation.current === savedLoadId) {
        setSaveError(caught instanceof Error ? caught.message : t("Request failed"));
        onDirtyChange?.(draft !== normalizedOriginal);
      }
    } finally {
      setSavingLoadId((activeId) => (activeId === savedLoadId ? null : activeId));
    }
  }

  return (
    <Sheet open={entry !== null} modal={modal} disablePointerDismissal={!modal}
      onOpenChange={(open) => { if (!open && !saving) onClose(); }}>
      <SheetContent
        container={modal ? undefined : container}
        side="right"
        showOverlay={modal}
        showCloseButton={false}
        initialFocus={modal}
        finalFocus={() => returnFocus.current?.isConnected ? returnFocus.current : false}
        className={modal
          ? expanded
            ? "inset-0! h-full! w-full! max-w-none! gap-0 border-0 bg-card p-0 motion-reduce:transition-none"
            : "inset-0! m-auto h-[82dvh]! w-[92vw]! max-w-[880px]! gap-0 overflow-hidden rounded-xl border bg-card p-0 motion-reduce:transition-none"
          : "absolute! inset-0! z-10 h-full! w-full! max-w-none! gap-0 rounded-none border-0 bg-card p-0 shadow-none motion-reduce:transition-none"
        }
      >
        <SheetHeader className="flex h-12 shrink-0 flex-row items-center gap-1 border-b px-3 py-2">
          {isImage ? (
            <FileImage className="size-5 shrink-0 text-muted-foreground" strokeWidth={1.5} />
          ) : isBinary ? (
            <File className="size-5 shrink-0 text-muted-foreground" strokeWidth={1.5} />
          ) : (
            <FileText className="size-5 shrink-0 text-muted-foreground" strokeWidth={1.5} />
          )}
          <SheetTitle className="min-w-0 flex-1 truncate text-sm font-medium">
            {entry?.name ?? t("File preview")}
          </SheetTitle>
          <SheetDescription className="sr-only">{t("File preview")}</SheetDescription>
          {!editing && entry && (
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="rounded-md"
              disabled={downloading}
              aria-label={t("Download")}
              onClick={() => void handleDownload()}
            >
              {downloading ? <Spinner className="size-4" /> : <Download />}
            </Button>
          )}
          {!editing && canOpenEditor && <Button type="button" variant="ghost" size="icon-sm" className="rounded-md"
            aria-label={t("Edit content")} onClick={() => onEditingChange(true)}><FilePenLine /></Button>}
          <Button type="button" variant="ghost" size="icon-sm" className="rounded-md"
            aria-label={t(expanded ? "Restore preview width" : "Expand preview")} onClick={onExpand}>
            {expanded ? <Minimize2 /> : <Maximize2 />}
          </Button>
          <SheetClose disabled={saving} render={<Button type="button" variant="ghost" size="icon-sm" className="rounded-md" aria-label={t("Close preview")} />}>
            <X />
          </SheetClose>
        </SheetHeader>
        {!editing && !isBinary && (isMarkdownPath(path) || isHtml) && (
          <Tabs value={viewMode} onValueChange={(value) => setViewMode(value as "preview" | "source")}
            className="shrink-0 px-4 py-2">
            <TabsList className="gap-1">
              <TabsTrigger value="preview" className="rounded-sm border-b-2 border-transparent px-3 py-1.5 text-xs hover:bg-accent data-active:border-primary data-active:bg-selection data-active:text-selection-foreground data-active:hover:bg-selection">
                {t("Preview file")}
              </TabsTrigger>
              <TabsTrigger value="source" className="rounded-sm border-b-2 border-transparent px-3 py-1.5 text-xs hover:bg-accent data-active:border-primary data-active:bg-selection data-active:text-selection-foreground data-active:hover:bg-selection">
                {t("Source code")}
              </TabsTrigger>
            </TabsList>
          </Tabs>
        )}
        {editing ? (
          <form className="flex min-h-0 flex-1 flex-col" onSubmit={(event) => { event.preventDefault(); void save(); }}>
            {canEdit ? <Textarea autoFocus aria-label={t("File content")} value={draft} maxLength={MAX_EDIT_CHARS} disabled={saving}
              onChange={(event) => {
                const nextDraft = event.target.value;
                setDraft(nextDraft);
                onDirtyChange?.(nextDraft !== normalizedOriginal);
              }}
              className="h-full min-h-0 flex-1 resize-none rounded-none border-0 px-5 py-4 font-mono text-xs leading-6 field-sizing-fixed" />
              : <div className="min-h-0 flex-1 overflow-auto">
                  {tooLargeToEdit && current && !file.loading && !file.error ? <p role="alert" className="px-5 py-4 text-sm text-destructive">{t("This file is too large to edit")}</p>
                    : <FileContentViewer path={path} content="" loading={!current || file.loading} error={current ? file.error : ""} />}
                </div>}
            {saveError && <p role="alert" className="px-5 py-2 text-sm text-destructive">{saveError}</p>}
            <div className="flex shrink-0 justify-end gap-2 px-5 py-3">
              <Button type="button" variant="ghost" disabled={saving} onClick={() => onEditingChange(false)}>{t("Cancel")}</Button>
              <Button type="submit" disabled={!canEdit || saving || !isDirty}>
                {t(saving ? "Processing..." : "Save")}
              </Button>
            </div>
          </form>
        ) : <div className="flex min-h-0 flex-1 flex-col overflow-auto">
          {isImage ? (
            <WorkspaceImagePreview
              key={path}
              name={entry?.name ?? (path.split("/").pop() || path)}
              imageUrl={current ? file.objectUrl : ""}
              loading={!current || file.loading}
              error={current ? file.error : ""}
            />
          ) : previewPdf && (!current || file.loading) ? (
            <FileContentViewer path={path} content="" loading />
          ) : previewPdf && file.objectUrl ? (
            <object type="application/pdf" data={file.objectUrl} title={entry?.name} className="min-h-56 w-full flex-1">
              {t("Download this file to view its contents.")}
            </object>
          ) : isBinary ? (
            <Empty className="min-h-56 flex-1">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <File aria-hidden="true" />
                </EmptyMedia>
                <EmptyTitle>{t("Unable to preview file")}</EmptyTitle>
                {current && file.error && file.error !== t("Unable to preview file") && (
                  <EmptyDescription role="alert">{file.error}</EmptyDescription>
                )}
                <EmptyDescription>{t("Download this file to view its contents.")}</EmptyDescription>
              </EmptyHeader>
              <EmptyContent>
                <Button type="button" variant="outline" size="sm" disabled={downloading} onClick={() => void handleDownload()}>
                  {downloading ? <Spinner className="size-3.5" /> : <Download className="size-3.5" aria-hidden="true" />}
                  {t("Download")}
                </Button>
              </EmptyContent>
            </Empty>
          ) : isHtml && viewMode === "preview" && current && file.content && !file.truncated ? (
            <WorkspaceHtmlPreview name={entry?.name ?? path} content={file.content} />
          ) : (
            <FileContentViewer path={path} content={current ? file.content : ""}
              loading={!current || file.loading} error={current ? file.error : ""}
              truncated={current && file.truncated} viewMode={viewMode} />
          )}
        </div>}
      </SheetContent>
    </Sheet>
  );
}
