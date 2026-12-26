import { FileTypeIcon } from "@/components/common/FileTypeIcon";
import { isImagePath } from "@/components/common/file-content-viewer";
import folderIcon from "@/assets/folder.svg";
import {
  Download,
  FilePenLine,
  FolderOpen,
  MoreHorizontal,
  Pencil,
  Trash2,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Empty,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty";
import { Item, ItemActions, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item";
import { useTranslation } from "@/i18n";
import { cn } from "@/lib/utils";
import { isBinaryPath } from "@/pages/sandbox/components/WorkspacePreview";
import type { WorkspaceEntry, WorkspaceFileAction } from "@/pages/sandbox/types";

interface WorkspaceFileListProps {
  entries: WorkspaceEntry[];
  selectedPath: string | null;
  query: string;
  onSelect: (entry: WorkspaceEntry) => void;
  onOpenFolder: (path: string) => void;
  onAction: (entry: WorkspaceEntry, action: WorkspaceFileAction) => void;
  onDownload?: (entry: WorkspaceEntry) => void;
}

function formatFileSize(size: number | null): string {
  if (size === null || !Number.isFinite(size) || size < 0) return "";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  if (size < 1024 * 1024 * 1024) return `${(size / (1024 * 1024)).toFixed(1)} MB`;
  return `${(size / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

function formatModifiedAt(value: string, locale: string): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat(locale, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

export default function WorkspaceFileList({
  entries,
  selectedPath,
  query,
  onSelect,
  onOpenFolder,
  onAction,
  onDownload,
}: WorkspaceFileListProps) {
  const { t, i18n } = useTranslation();
  const normalized = query.trim().toLocaleLowerCase();
  const visibleEntries = entries
    .filter((entry) => entry.name.toLocaleLowerCase().includes(normalized))
    .filter((entry) => !(entry.name === "outputs" && entry.path === "/workspace/outputs"))
    .sort((left, right) => {
      if (left.kind !== right.kind) return left.kind === "directory" ? -1 : 1;
      return left.name.localeCompare(right.name, undefined, { numeric: true });
    });

  return (
    <ItemGroup aria-label={t("Workspace files")} className="gap-1 p-3">
      {visibleEntries.length ? (
        visibleEntries.map((entry) => {
          const selected = entry.path === selectedPath;
          const isDir = entry.kind === "directory";
          const nonEditable =
            entry.fileType === "image" ||
            isImagePath(entry.path) ||
            isBinaryPath(entry.path);
          const formattedSize = isDir ? "" : formatFileSize(entry.size);
          const formattedModified = isDir
            ? ""
            : formatModifiedAt(entry.modifiedAt, i18n.language);
          return (
            <div key={entry.path} role="listitem">
              <Item
                className={cn(
                  "h-12 flex-nowrap gap-0 rounded-md border-0 p-0 hover:bg-muted",
                  selected &&
                    "bg-selection text-selection-foreground hover:bg-selection",
                )}
              >
                <Button
                  type="button"
                  variant="ghost"
                  aria-label={entry.name}
                  className="h-full min-w-0 flex-1 justify-start gap-2.5 rounded-md px-3 text-left font-normal hover:bg-transparent aria-[current=true]:text-selection-foreground aria-[current=true]:hover:text-selection-foreground"
                  aria-current={selected ? "true" : undefined}
                  onClick={() =>
                    isDir ? onOpenFolder(entry.path) : onSelect(entry)
                  }
                >
                  <ItemMedia className="text-muted-foreground">
                    {isDir ? (
                      <img src={folderIcon} alt="" className="size-5 shrink-0" />
                    ) : (
                      <FileTypeIcon name={entry.name} />
                    )}
                  </ItemMedia>
                  <ItemTitle className="min-w-0 flex-1 truncate font-normal">
                    {entry.name}
                  </ItemTitle>
                  {!isDir && (formattedSize || formattedModified) && (
                    <span
                      className={cn(
                        "ml-auto flex shrink-0 items-center gap-4 text-xs tabular-nums",
                        selected
                          ? "text-selection-foreground/75"
                          : "text-muted-foreground",
                      )}
                    >
                      {formattedSize && (
                        <span className="whitespace-nowrap">
                          {formattedSize}
                        </span>
                      )}
                      {formattedModified && (
                        <span className="hidden whitespace-nowrap sm:inline">
                          {formattedModified}
                        </span>
                      )}
                    </span>
                  )}
                </Button>
                {entry.kind === "file" && (
                  <ItemActions className="pr-3">
                    <DropdownMenu>
                      <DropdownMenuTrigger
                        render={
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon-sm"
                            className="rounded-md"
                          />
                        }
                        aria-label={t("File actions: {{name}}", {
                          name: entry.name,
                        })}
                      >
                        <MoreHorizontal />
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end" className="w-36">
                        {onDownload && (
                          <DropdownMenuItem
                            onClick={() => onDownload(entry)}
                          >
                            <Download />
                            {t("Download")}
                          </DropdownMenuItem>
                        )}
                        <DropdownMenuItem
                          onClick={() => onAction(entry, "rename")}
                        >
                          <Pencil />
                          {t("Rename")}
                        </DropdownMenuItem>
                        {!nonEditable && (
                          <DropdownMenuItem
                            onClick={() => onAction(entry, "edit")}
                          >
                            <FilePenLine />
                            {t("Edit content")}
                          </DropdownMenuItem>
                        )}
                        <DropdownMenuItem
                          variant="destructive"
                          onClick={() => onAction(entry, "delete")}
                        >
                          <Trash2 />
                          {t("Delete")}
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </ItemActions>
                )}
              </Item>
            </div>
          );
        })
      ) : (
        <Empty className="min-h-48 py-12">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <FolderOpen aria-hidden="true" />
            </EmptyMedia>
            <EmptyTitle>
              {t(normalized ? "No matching files" : "This folder is empty")}
            </EmptyTitle>
          </EmptyHeader>
        </Empty>
      )}
    </ItemGroup>
  );
}
