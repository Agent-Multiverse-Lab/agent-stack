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

import { Checkbox } from "@/components/ui/checkbox";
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
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useTranslation } from "@/i18n";
import { cn } from "@/lib/utils";
import { isBinaryPath } from "@/pages/sandbox/components/WorkspacePreview";
import type { WorkspaceEntry, WorkspaceFileAction } from "@/pages/sandbox/types";

interface WorkspaceFileListProps {
  entries: WorkspaceEntry[];
  selectedPath: string | null;
  checked: Set<string> | null;
  onCheck: (paths: Set<string>) => void;
  isFiltered: boolean;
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
    month: "2-digit",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

export default function WorkspaceFileList({
  entries,
  selectedPath,
  checked,
  onCheck,
  isFiltered,
  onSelect,
  onOpenFolder,
  onAction,
  onDownload,
}: WorkspaceFileListProps) {
  const { t, i18n } = useTranslation();
  const selectable = entries.filter((entry) => entry.kind !== "directory" || entry.path !== "/workspace/outputs");
  const allChecked = selectable.length > 0 && selectable.every((entry) => checked?.has(entry.path));
  return (
    <div className="@container">
      <Table aria-label={t("Workspace files")} className="table-fixed text-[13px]">
        <TableHeader>
          <TableRow>
            {checked && <TableHead className="w-9 pl-3">
              <Checkbox aria-label={t("Select all rows")} checked={allChecked} disabled={!selectable.length}
                onCheckedChange={(value) => onCheck(new Set(value ? selectable.map((entry) => entry.path) : []))} />
            </TableHead>}
            <TableHead className="px-3 text-muted-foreground">{t("Name")}</TableHead>
            <TableHead className="hidden w-[86px] px-3 text-muted-foreground @min-[320px]:table-cell">{t("Size")}</TableHead>
            <TableHead className="hidden w-40 px-3 text-muted-foreground @min-[520px]:table-cell">{t("Updated")}</TableHead>
            <TableHead className="w-16 px-1 text-center text-muted-foreground">{t("Actions")}</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {entries.map((entry) => {
            const selected = entry.path === selectedPath;
            const isDir = entry.kind === "directory";
            const protectedFolder = isDir && entry.path === "/workspace/outputs";
            const nonEditable = isDir || entry.fileType === "image" || isImagePath(entry.path) || isBinaryPath(entry.path);
            const modified = formatModifiedAt(entry.modifiedAt, i18n.language);
            return (
              <TableRow
                key={entry.path}
                className={cn(
                  "group/row relative hover:bg-accent motion-reduce:transition-none",
                  selected && "bg-selection text-selection-foreground hover:bg-selection",
                )}
              >
                {checked && <TableCell className="pl-3">
                  <Checkbox className="z-10" aria-label={t("Select {{name}}", { name: entry.name })}
                    checked={checked.has(entry.path)} disabled={protectedFolder}
                    onCheckedChange={(value) => {
                      const next = new Set(checked);
                      if (value) next.add(entry.path);
                      else next.delete(entry.path);
                      onCheck(next);
                    }} />
                </TableCell>}
                <TableCell className="p-0">
                  <Button
                    type="button"
                    variant="ghost"
                    aria-label={entry.name}
                    title={entry.name}
                    aria-current={selected ? "true" : undefined}
                    className="h-12 w-full min-w-0 justify-start gap-2 rounded-none px-3 text-[13px] font-normal text-inherit after:absolute after:inset-0 hover:bg-transparent hover:text-inherit focus-visible:ring-inset"
                    onClick={() => isDir ? onOpenFolder(entry.path) : onSelect(entry)}
                  >
                    {isDir ? (
                      <img src={folderIcon} alt="" className="size-[17px] shrink-0" />
                    ) : (
                      <FileTypeIcon name={entry.name} className="size-[17px]" />
                    )}
                    <span className="truncate">{entry.name}</span>
                  </Button>
                </TableCell>
                <TableCell className="hidden px-3 py-2 text-xs whitespace-nowrap text-muted-foreground tabular-nums @min-[320px]:table-cell">
                  {isDir ? "–" : formatFileSize(entry.size)}
                </TableCell>
                <TableCell className="hidden px-3 py-2 text-xs whitespace-nowrap text-muted-foreground tabular-nums @min-[520px]:table-cell">
                  {modified && <time dateTime={entry.modifiedAt}>{modified}</time>}
                </TableCell>
                <TableCell className="p-0 text-center">
                  {!protectedFolder && (
                    <DropdownMenu>
                      <DropdownMenuTrigger
                        render={
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon-sm"
                            className="relative text-muted-foreground group-hover/row:text-foreground"
                          />
                        }
                        aria-label={t("File actions: {{name}}", {
                          name: entry.name,
                        })}
                      >
                        <MoreHorizontal />
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end" className="w-36">
                        {!isDir && onDownload && (
                          <DropdownMenuItem
                            onClick={() => onDownload(entry)}
                          >
                            <Download />
                            {t("Download")}
                          </DropdownMenuItem>
                        )}
                        {!isDir && <DropdownMenuItem
                          onClick={() => onAction(entry, "rename")}
                        >
                          <Pencil />
                          {t("Rename")}
                        </DropdownMenuItem>}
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
                  )}
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
      {!entries.length && (
        <Empty className="min-h-48 py-12">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <FolderOpen aria-hidden="true" />
            </EmptyMedia>
            <EmptyTitle>
              {t(isFiltered ? "No matching files" : "This folder is empty")}
            </EmptyTitle>
          </EmptyHeader>
        </Empty>
      )}
    </div>
  );
}
