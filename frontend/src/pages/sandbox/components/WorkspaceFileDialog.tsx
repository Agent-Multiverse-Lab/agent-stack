import { useState } from "react";
import { toast } from "sonner";

import { deleteSandboxFile, renameSandboxFile } from "@/api/sandbox";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Field, FieldError } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/spinner";
import { useTranslation } from "@/i18n";
import type { WorkspaceEntry } from "@/pages/sandbox/types";

interface WorkspaceFileDialogProps {
  threadId: string;
  entry: WorkspaceEntry;
  action: "rename" | "delete";
  onClose: () => void;
  onComplete: (path: string | null) => void;
}

export default function WorkspaceFileDialog({ threadId, entry, action, onClose, onComplete }: WorkspaceFileDialogProps) {
  const { t } = useTranslation();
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
    try {
      if (action === "rename") {
        const response = await renameSandboxFile(threadId, entry.path, trimmedName);
        toast.success(t("File renamed"));
        onComplete(response.path);
      } else {
        await deleteSandboxFile(threadId, entry.path);
        toast.success(t("File deleted"));
        onComplete(null);
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("Request failed"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !saving) onClose(); }}>
      <DialogContent showCloseButton={!saving}>
        <DialogHeader>
          <DialogTitle>{t(action === "rename" ? "Rename file" : "Delete file")}</DialogTitle>
          <DialogDescription className={action === "rename" ? "sr-only" : "break-words"}>
            {action === "rename" ? entry.name : t("Delete {{name}}?", { name: entry.name })}
          </DialogDescription>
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
