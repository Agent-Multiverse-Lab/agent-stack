import { useEffect, useRef, useState, type DragEvent } from "react";
import { toast } from "sonner";

import { uploadSandboxFile } from "@/api/sandbox";
import i18n, { useTranslation } from "@/i18n";

interface UploadEntry {
  file: File;
  relativePath: string;
}

const encoder = new TextEncoder();

async function readDirectory(directory: FileSystemDirectoryEntry, prefix: string, files: UploadEntry[]) {
  const reader = directory.createReader();
  // Chromium may return only the first 100 children per read.
  while (true) {
    const batch = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
    if (!batch.length) return;
    for (const child of batch) {
      const relativePath = `${prefix}/${child.name}`;
      if (child.isDirectory) {
        await readDirectory(child as FileSystemDirectoryEntry, relativePath, files);
      } else if (child.isFile) {
        const file = await new Promise<File>((resolve, reject) => (child as FileSystemFileEntry).file(resolve, reject));
        files.push({ file, relativePath });
      }
    }
  }
}

async function collectDrop(data: DataTransfer) {
  const files: UploadEntry[] = [];
  const folders: FileSystemDirectoryEntry[] = [];
  // Take references to every root before the drop handler returns and the data store closes.
  if (data.items?.length) {
    for (const item of Array.from(data.items)) {
      if (item.kind !== "file") continue;
      const entry = item.webkitGetAsEntry?.();
      if (entry?.isDirectory) {
        folders.push(entry as FileSystemDirectoryEntry);
      } else {
        const file = item.getAsFile();
        if (!file) throw new Error(i18n.t("Upload failed"));
        files.push({ file, relativePath: file.name });
      }
    }
  } else {
    for (const file of Array.from(data.files)) files.push({ file, relativePath: file.name });
  }
  for (const folder of folders) await readDirectory(folder, folder.name, files);
  return files;
}

function invalidSegment(part: string) {
  return !part || part === "." || part === ".." || part.trimEnd() !== part ||
    /[\\\p{Cc}]/u.test(part) || encoder.encode(part).length > 255;
}

function validateSelection(parent: string, entries: UploadEntry[], folder: boolean) {
  const paths = new Set<string>();
  const depth = parent.split("/").length - 2;
  for (const { relativePath, file } of entries) {
    const parts = relativePath.split("/");
    if (
      (folder && parts.length < 2) || parts.at(-1) !== file.name || /^\p{L}:$/u.test(parts[0]) ||
      depth + parts.length > 64 || encoder.encode(`${parent}/${relativePath}`).length > 4096 ||
      parts.some(invalidSegment) || paths.has(relativePath)
    ) {
      throw new Error(i18n.t("Invalid upload path for {{name}}", { name: file.name }));
    }
    paths.add(relativePath);
    if (file.size > 128 * 1024 * 1024) {
      throw new Error(i18n.t("{{name}} exceeds the 128 MiB upload limit", { name: relativePath }));
    }
  }
  // A dropped file and a separate folder can share the same root name.
  for (const path of paths) {
    for (let slash = path.indexOf("/"); slash >= 0; slash = path.indexOf("/", slash + 1)) {
      const prefix = path.slice(0, slash);
      if (paths.has(prefix)) throw new Error(i18n.t("Invalid upload path for {{name}}", { name: prefix }));
    }
  }
}

export function useWorkspaceUpload(currentPath: string, onRefresh: () => void) {
  const { t } = useTranslation();
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const [counts, setCounts] = useState<{ done: number; total: number } | null>(null);
  const busy = useRef(false);
  const activePath = useRef<string | null>(currentPath);

  useEffect(() => {
    activePath.current = currentPath;
    setUploadError("");
    return () => { activePath.current = null; };
  }, [currentPath]);

  async function upload(collect: () => Promise<UploadEntry[]>, folder = false) {
    if (busy.current) return;
    busy.current = true;
    setUploadError("");
    setCounts({ done: 0, total: 0 });
    let done = 0;
    let entries: UploadEntry[] = [];
    let attempted = false;
    try {
      entries = await collect();
      validateSelection(currentPath, entries, folder);
      for (const { file, relativePath } of entries) {
        if (!activePath.current) return;
        setCounts({ done, total: entries.length });
        attempted = true;
        await uploadSandboxFile("@personal", currentPath, file, relativePath);
        done++;
      }
      if (!activePath.current) return;
      if (done) toast.success(t("Successfully uploaded {{files}} file(s)", { files: done }));
      else if (activePath.current === currentPath) setUploadError(t("This folder is empty"));
    } catch (caught) {
      const error = caught instanceof Error ? caught.message : t("Upload failed");
      const message = attempted && entries[done]
        ? t("Upload stopped at {{name}} ({{done}}/{{total}} uploaded). {{error}}", {
            name: entries[done].relativePath, done, total: entries.length, error,
          })
        : error;
      if (activePath.current === currentPath) setUploadError(message);
      else if (activePath.current) toast.error(message);
    } finally {
      busy.current = false;
      setCounts(null);
      if (attempted && activePath.current) onRefresh();
    }
  }

  function onFiles(files: FileList | null, folder: boolean) {
    if (!files?.length) return;
    void upload(async () => Array.from(files, (file) => ({
      file, relativePath: folder ? file.webkitRelativePath || "" : file.name,
    })), folder);
  }

  const dropProps = {
    onDragOver(event: DragEvent<HTMLElement>) {
      if (!event.dataTransfer.types?.includes("Files") && !event.dataTransfer.files?.length) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = busy.current ? "none" : "copy";
      setDragging(!busy.current);
    },
    onDragLeave(event: DragEvent<HTMLElement>) {
      if (!(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget))) setDragging(false);
    },
    onDrop(event: DragEvent<HTMLElement>) {
      event.preventDefault();
      setDragging(false);
      const data = event.dataTransfer;
      if (data.files?.length || data.types?.includes("Files") || Array.from(data.items ?? []).some((item) => item.kind === "file")) {
        void upload(() => collectDrop(data));
      }
    },
  };
  const progress = !counts ? "" : counts.total ? t("Uploaded {{done}} of {{total}}", counts) : t("Uploading…");
  return { fileInput, folderInput, onFiles, dropProps, dragging, uploading: counts !== null, uploadError, progress };
}
