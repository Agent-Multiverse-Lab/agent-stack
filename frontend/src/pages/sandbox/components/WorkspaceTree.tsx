import folderIcon from "@/assets/folder.svg";
import { useEffect, useRef, useState } from "react";
import { ChevronRight, Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Spinner } from "@/components/ui/spinner";
import { useTranslation } from "@/i18n";
import { cn } from "@/lib/utils";
import type { WorkspaceTreeNode } from "@/pages/sandbox/types";

interface WorkspaceTreeProps {
  nodes: WorkspaceTreeNode[];
  currentPath: string;
  onSelect: (path: string) => void;
  onUpload?: (files: File[]) => void;
  isUploading?: boolean;
  uploadError?: string;
}

function ancestorPaths(targetPath: string): string[] {
  const parts = targetPath.split("/").filter(Boolean);
  const paths: string[] = [];
  let acc = "";
  for (const part of parts) {
    acc += `/${part}`;
    paths.push(acc);
  }
  return paths;
}

function filterVisibleChildren(children?: WorkspaceTreeNode[]): WorkspaceTreeNode[] {
  return (children ?? []).filter(
    (folder) => !(folder.name === "outputs" && folder.path === "/workspace/outputs"),
  );
}

export default function WorkspaceTree({
  nodes,
  currentPath,
  onSelect,
  onUpload,
  isUploading = false,
  uploadError,
}: WorkspaceTreeProps) {
  const { t } = useTranslation();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [expandedPaths, setExpandedPaths] = useState<Set<string>>(
    () => new Set(ancestorPaths(currentPath)),
  );

  useEffect(() => {
    const ancestors = ancestorPaths(currentPath);
    setExpandedPaths((previous) => {
      let changed = false;
      const next = new Set(previous);
      for (const ancestor of ancestors) {
        if (!next.has(ancestor)) {
          next.add(ancestor);
          changed = true;
        }
      }
      return changed ? next : previous;
    });
  }, [currentPath]);

  function toggleExpanded(path: string) {
    setExpandedPaths((previous) => {
      const next = new Set(previous);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }

  function renderNode(node: WorkspaceTreeNode, depth: number) {
    const children = filterVisibleChildren(node.children);
    const hasChildren = children.length > 0;
    const isExpanded = expandedPaths.has(node.path);
    const isSelected = currentPath === node.path;
    const displayName = node.path === "/workspace" ? t("Workspace") : node.name;

    return (
      <div key={node.path} className="flex flex-col gap-0.5">
        <div
          className="flex items-center gap-0.5"
          style={{ paddingLeft: `${depth * 12}px` }}
        >
          {hasChildren ? (
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              className="size-6 shrink-0 rounded-sm text-muted-foreground hover:text-foreground"
              aria-expanded={isExpanded}
              aria-label={t(isExpanded ? "Collapse {{name}}" : "Expand {{name}}", {
                name: displayName,
              })}
              onClick={() => toggleExpanded(node.path)}
            >
              <ChevronRight
                aria-hidden="true"
                className={cn(
                  "size-3.5 transition-transform",
                  isExpanded && "rotate-90",
                )}
              />
            </Button>
          ) : (
            <span aria-hidden="true" className="size-6 shrink-0" />
          )}
          <Button
            type="button"
            variant="ghost"
            className={cn(
              "h-8 min-w-0 flex-1 justify-start gap-2 rounded-md px-1.5 text-[13px] font-medium",
              isSelected &&
                "bg-selection text-selection-foreground hover:bg-selection",
            )}
            aria-current={isSelected ? "page" : undefined}
            onClick={() => {
              if (hasChildren && !isExpanded) {
                setExpandedPaths((previous) => {
                  const next = new Set(previous);
                  next.add(node.path);
                  return next;
                });
              }
              onSelect(node.path);
            }}
          >
            <img src={folderIcon} alt="" className="size-4 shrink-0" />
            <span className="truncate">{displayName}</span>
          </Button>
        </div>
        {hasChildren && isExpanded && (
          <div className="flex flex-col gap-0.5">
            {children.map((child) => renderNode(child, depth + 1))}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 w-[200px] shrink-0 flex-col overflow-hidden bg-card">
      {onUpload && (
        <div className="border-b border-border p-2">
          <Input
            ref={fileInputRef}
            type="file"
            multiple
            className="hidden"
            aria-label={t("Add document")}
            onChange={(event) => {
              const files = Array.from(event.target.files ?? []);
              if (files.length > 0) {
                onUpload(files);
              }
              event.target.value = "";
            }}
          />
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-8 w-full justify-center gap-1.5 text-xs font-medium"
            disabled={isUploading}
            onClick={() => fileInputRef.current?.click()}
          >
            {isUploading ? (
              <Spinner className="size-3.5" />
            ) : (
              <Upload className="size-3.5" />
            )}
            <span>{t("Add document")}</span>
          </Button>
          {uploadError && (
            <p
              role="alert"
              className="mt-1.5 rounded-md bg-destructive/10 px-2 py-1.5 text-xs leading-relaxed break-words whitespace-normal text-destructive"
            >
              {uploadError}
            </p>
          )}
        </div>
      )}

      <ScrollArea className="h-full min-h-0 flex-1">
        <nav aria-label={t("Workspace folders")} className="flex flex-col gap-0.5 p-2">
          {nodes.map((node) => renderNode(node, 0))}
        </nav>
      </ScrollArea>
    </div>
  );
}
