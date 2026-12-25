import { useEffect, useState } from "react";
import { Container, RefreshCw } from "lucide-react";

import { cancelDockerCommand, listDockerInstances, rebuildDockerInstance, type DockerCommand, type DockerInstance } from "@/api/sandbox";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ScrollArea } from "@/components/ui/scroll-area";
import { useTranslation } from "@/i18n";

const labels = { idle: "Idle", running: "Command running", releasing: "Releasing container" } as const;

export default function DockerRuntime() {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);

  return (
    <>
      <Button variant="ghost" size="sm" aria-label={t("Docker instances")} onClick={() => setOpen(true)}>
        <Container /> Docker
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        {open && <InstanceList />}
      </Dialog>
    </>
  );
}

function canRebuild(item: DockerInstance) {
  return item.status === "idle" && !item.commands?.length && !item.command_id;
}

function CommandRow({ generation, command, disabled, refresh }: {
  generation: string;
  command: DockerCommand;
  disabled: boolean;
  refresh: () => void;
}) {
  const { t } = useTranslation();
  const [request, setRequest] = useState<"idle" | "cancelling" | "failed">("idle");
  const cancelling = command.cancel_requested || request === "cancelling";
  const label = cancelling ? t("Cancelling") : t("Cancel command");

  async function cancel() {
    if (disabled || cancelling) return;
    setRequest("cancelling");
    try {
      await cancelDockerCommand(generation, command.command_id);
    } catch {
      setRequest("failed");
    } finally {
      refresh();
    }
  }

  return (
    <li className="space-y-1 py-2">
      <div className="flex items-center gap-2">
        <div className="min-w-0 flex-1 space-y-1">
          <p className="break-all">{t("Command ID")} · <code>{command.command_id}</code></p>
          <p className="text-muted-foreground">{t("Cleanup deadline")} · {new Date(command.deadline).toLocaleString()}</p>
        </div>
        <Button variant="outline" size="sm" disabled={disabled || cancelling}
          aria-label={`${label} ${command.command_id}`} onClick={() => void cancel()}>
          {label}
        </Button>
      </div>
      {request === "failed" && !cancelling && (
        <p role="alert" className="text-destructive">{t("Could not cancel the command. Refresh and try again.")}</p>
      )}
    </li>
  );
}

function InstanceList() {
  const { t } = useTranslation();
  const [instances, setInstances] = useState<DockerInstance[]>();
  const [revision, setRevision] = useState(0);
  const [confirm, setConfirm] = useState<string>();
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const [writeFailed, setWriteFailed] = useState(false);

  useEffect(() => {
    if (saving) return;
    const controller = new AbortController();
    let timer: number | undefined;
    async function load() {
      try {
        const items = await listDockerInstances(controller.signal);
        if (controller.signal.aborted) return;
        setInstances(items);
        setFailed(false);
        setConfirm((id) => items.some((item) => item.generation === id && canRebuild(item)) ? id : undefined);
      } catch {
        if (!controller.signal.aborted) setFailed(true);
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(load, 3000);
      }
    }
    void load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [revision, saving]);

  async function rebuild(id: string) {
    if (saving || failed || confirm !== id) return;
    setSaving(true);
    setWriteFailed(false);
    try {
      await rebuildDockerInstance(id);
      setInstances((items) => items?.map((item) => item.generation === id ? { ...item, status: "releasing" } : item));
    } catch {
      setWriteFailed(true);
    } finally {
      setSaving(false);
      setConfirm(undefined);
      setRevision((value) => value + 1);
    }
  }

  return (
    <DialogContent className="sm:max-w-xl">
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2">
          {t("Docker instances")}
          <Button size="icon-sm" variant="ghost" disabled={saving} aria-label={t("Refresh instances")}
            onClick={() => { setWriteFailed(false); setRevision((value) => value + 1); }}>
            <RefreshCw />
          </Button>
        </DialogTitle>
        <DialogDescription>{t("Each run has its own container. Workspace files are shared.")}</DialogDescription>
      </DialogHeader>
      {failed && <p role="alert" className="text-sm text-destructive">{t("Cannot load Docker instances.")}</p>}
      {writeFailed && <p role="alert" className="text-sm text-destructive">{t("Cannot rebuild this instance. Refresh and check whether it is idle.")}</p>}
      {!failed && !instances && <p role="status" className="text-sm text-muted-foreground">{t("Loading…")}</p>}
      {!failed && instances?.length === 0 && <p className="py-6 text-center text-sm text-muted-foreground">{t("No Docker instances in use")}</p>}
      {instances && instances.length > 0 && (
        <ScrollArea className="min-w-0 [&_[data-slot=scroll-area-viewport]]:max-h-[55dvh]">
          <ul className="divide-y divide-border">
            {instances.map((item) => (
              <li key={item.generation} className="space-y-2 py-3 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={item.status === "running" ? "default" : "secondary"}>{t(labels[item.status])}</Badge>
                  <span className="min-w-0 flex-1 truncate font-mono" title={item.run_id}>Run {item.run_id}</span>
                  {canRebuild(item) && confirm !== item.generation && (
                    <Button variant="outline" size="sm" disabled={failed || saving}
                      onClick={() => { setWriteFailed(false); setConfirm(item.generation); }}>
                      {t("Rebuild")}
                    </Button>
                  )}
                </div>
                <p className="break-all text-muted-foreground">{t("Session")} · {item.thread_id}</p>
                {item.commands?.length ? (
                  <ul className="divide-y divide-border">
                    {item.commands.map((command) => (
                      <CommandRow key={command.command_id} generation={item.generation} command={command}
                        disabled={failed || item.status !== "running"} refresh={() => setRevision((value) => value + 1)} />
                    ))}
                  </ul>
                ) : item.command_id && (
                  <>
                    <p className="break-all text-muted-foreground">{t("Command ID")} · {item.command_id}</p>
                    {item.deadline && <p className="text-muted-foreground">{t("Cleanup deadline")} · {new Date(item.deadline).toLocaleString()}</p>}
                  </>
                )}
                {confirm === item.generation && canRebuild(item) && (
                  <>
                    <p>{t("Temporary files and background processes will be removed. The next command creates a new container.")}</p>
                    <div className="flex justify-end gap-2">
                      <Button variant="ghost" size="sm" disabled={saving} onClick={() => setConfirm(undefined)}>{t("Cancel")}</Button>
                      <Button variant="destructive" size="sm" disabled={saving || failed} onClick={() => void rebuild(item.generation)}>
                        {t("Confirm rebuild")}
                      </Button>
                    </div>
                  </>
                )}
              </li>
            ))}
          </ul>
        </ScrollArea>
      )}
    </DialogContent>
  );
}
