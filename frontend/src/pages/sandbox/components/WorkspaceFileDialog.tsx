import { useState } from "react";
import { toast } from "sonner";

import { deleteSandboxFile, deleteWorkspaceDirectory, renameSandboxFile } from "@/api/sandbox";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Field, FieldError } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/spinner";
import { useTranslation } from "@/i18n";
import type { WorkspaceEntry } from "@/pages/sandbox/types";

interface WorkspaceFileDialogProps {
  threadId: string;
  entries: WorkspaceEntry[];
  action: "rename" | "delete";
  onClose: () => void;
  onComplete: (entries: WorkspaceEntry[], path: string | null, partial: boolean) => void;
}

export default function WorkspaceFileDialog({ threadId, entries, action, onClose, onComplete }: WorkspaceFileDialogProps) {
  const { t } = useTranslation();
  const [remaining, setRemaining] = useState(entries);
  const entry = remaining[0];
  const batch = remaining.length > 1;
  const includesFolder = remaining.some((item) => item.kind === "directory");
  const [name, setName] = useState(entry.name);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const trimmedName = name.trim();
  const validationError =
    action !== "rename"
      ? ""
      : !trimmedName
        ? t("File name cannot be empty")
        : [".", ".."].includes(trimmedName) || /[/\\\0]/.test(name)
          ? t("Invalid file name")
          : "";
  const canSubmit =
    !saving &&
    (action === "delete" || (!validationError && trimmedName !== entry.name));

  async function submit() {
    if (!canSubmit) return;
    setSaving(true);
    setError("");
    const deleted: WorkspaceEntry[] = [];
    try {
      if (action === "rename") {
        const response = await renameSandboxFile(threadId, entry.path, trimmedName);
        toast.success(t("File renamed"));
        onComplete(entries, response.path, false);
      } else {
        for (const item of remaining) {
          if (item.kind === "directory") await deleteWorkspaceDirectory(item.path);
          else await deleteSandboxFile(threadId, item.path);
          deleted.push(item);
        }
        toast.success(t("Deleted {{count}} items", { count: deleted.length, defaultValue_one: "Deleted {{count}} item" }));
        onComplete(deleted, null, false);
      }
    } catch (caught) {
      const message = caught instanceof Error ? caught.message : t("Request failed");
      if (deleted.length) {
        setRemaining(remaining.slice(deleted.length));
        onComplete(deleted, null, true);
      }
      setError(batch ? t("Stopped at {{name}} after deleting {{count}} items. {{error}}", {
        name: remaining[deleted.length].name, count: deleted.length, error: message,
      }) : message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !saving) onClose(); }}>
      <DialogContent showCloseButton={!saving}>
        <DialogHeader>
          <DialogTitle>{t(action === "rename" ? "Rename file" : batch ? "Delete selected items" : includesFolder ? "Delete folder" : "Delete file")}</DialogTitle>
          <DialogDescription className={action === "rename" ? "sr-only" : "wrap-anywhere"}>
            {action === "rename" ? entry.name : batch
              ? t("Permanently delete {{count}} items?", { count: remaining.length })
              : t("{{name}} will be permanently deleted.", { name: entry.name })}
            {includesFolder && <> {t("All files and subfolders inside will also be deleted.")}</>}
          </DialogDescription>
          {batch && <ul className="max-h-40 overflow-auto text-sm">
            {remaining.map((item) => <li key={item.path} className="wrap-anywhere">{item.name}{item.kind === "directory" && "/"}</li>)}
          </ul>}
        </DialogHeader>
        <form onSubmit={(event) => { event.preventDefault(); void submit(); }}>
          {action === "rename" && (
            <Field data-invalid={Boolean(validationError) || undefined}>
              <Input
                autoFocus
                aria-label={t("File name")}
                aria-invalid={Boolean(validationError) || undefined}
                value={name}
                maxLength={255}
                disabled={saving}
                onChange={(event) => {
                  setName(event.target.value);
                  if (error) setError("");
                }}
              />
              {validationError && <FieldError>{validationError}</FieldError>}
            </Field>
          )}
          {error && <FieldError className="mt-3">{error}</FieldError>}
          <DialogFooter className="mt-4">
            <Button type="button" variant="ghost" disabled={saving} onClick={onClose}>{t("Cancel")}</Button>
            <Button
              type="submit"
              variant={action === "delete" ? "destructive" : "default"}
              disabled={!canSubmit}
            >
              {saving && <Spinner aria-hidden="true" className="motion-reduce:animate-none" />}
              {t(saving ? "Processing..." : action === "rename" ? "Save" : "Delete")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
