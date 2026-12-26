import folderIcon from "@/assets/folder.svg";
import { useEffect, useState } from "react";
import { ChevronRight, Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Spinner } from "@/components/ui/spinner";
import { useTranslation } from "@/i18n";
import { cn } from "@/lib/utils";
import type { WorkspaceTreeNode } from "@/pages/sandbox/types";

interface WorkspaceTreeProps {
  nodes: WorkspaceTreeNode[];
  currentPath: string;
  onSelect: (path: string) => void;
  onUpload: () => void;
  isUploading: boolean;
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

export default function WorkspaceTree({
  nodes,
  currentPath,
  onSelect,
  onUpload,
  isUploading,
}: WorkspaceTreeProps) {
  const { t } = useTranslation();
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
    const children = node.children ?? [];
    const hasChildren = children.length > 0;
    const isExpanded = expandedPaths.has(node.path);
    const isSelected = currentPath === node.path;
    const displayName = node.path === "/workspace" ? t("All files") : node.name;

    return (
      <div key={node.path} className="flex flex-col gap-0.5">
        <div
          className={cn(
            "flex min-w-0 items-center rounded-md hover:bg-accent",
            isSelected && "bg-border hover:bg-border",
          )}
          style={{ paddingLeft: `${Math.max(0, Math.min(depth - 1, 6)) * 12}px` }}
        >
          <Button
            type="button"
            variant="ghost"
            className={cn(
              "h-9 min-w-0 flex-1 justify-start gap-2.5 rounded-md px-2.5 text-[13px] hover:bg-transparent",
              isSelected && "font-semibold",
            )}
            title={displayName}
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
          {hasChildren && (
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="mr-1 text-muted-foreground"
              aria-expanded={isExpanded}
              aria-label={t(isExpanded ? "Collapse {{name}}" : "Expand {{name}}", { name: displayName })}
              onClick={() => toggleExpanded(node.path)}
            >
              <ChevronRight
                aria-hidden="true"
                className={cn("size-3.5 transition-transform motion-reduce:transition-none", isExpanded && "rotate-90")}
              />
            </Button>
          )}
        </div>
        {hasChildren && isExpanded && (
          <div className="flex flex-col gap-0.5">
            {depth === 0 && (
              <div className="mt-3 px-2.5 pb-1 text-xs font-semibold text-muted-foreground">{t("Folders")}</div>
            )}
            {children.map((child) => renderNode(child, depth + 1))}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-4 overflow-hidden border-r bg-muted/60 py-4">
      <div className="px-3">
        <Button
          type="button"
          variant="outline"
          className="h-9 w-full justify-start gap-2.5 rounded-md px-2.5 text-[13px] font-medium"
          disabled={isUploading}
          onClick={onUpload}
        >
          {isUploading ? <Spinner /> : <Upload />}
          <span>{t(isUploading ? "Uploading…" : "Upload files")}</span>
        </Button>
      </div>
      <ScrollArea className="min-h-0 flex-1">
        <nav aria-label={t("Workspace folders")} className="flex min-w-0 flex-col gap-0.5 px-3 py-0.5">
          {nodes.map((node) => renderNode(node, 0))}
        </nav>
      </ScrollArea>
    </div>
  );
}
