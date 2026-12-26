import { useEffect, useState } from "react";
import { Container, RefreshCw } from "lucide-react";

import { cancelDockerCommand, listDockerInstances, rebuildDockerInstance, type DockerCommand, type DockerInstance } from "@/api/sandbox";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Spinner } from "@/components/ui/spinner";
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
  const { t, i18n } = useTranslation();
  const [request, setRequest] = useState<"idle" | "cancelling" | "failed">("idle");
  const [cancelError, setCancelError] = useState("");
  const cancelling = command.cancel_requested || request === "cancelling";
  const label = cancelling ? t("Cancelling") : t("Cancel command");

  async function cancel() {
    if (disabled || cancelling) return;
    setRequest("cancelling");
    setCancelError("");
    try {
      await cancelDockerCommand(generation, command.command_id);
    } catch (caught: unknown) {
      setRequest("failed");
      setCancelError(
        caught instanceof Error && caught.message.trim()
          ? caught.message
          : t("Could not cancel the command. Refresh and try again."),
      );
    } finally {
      refresh();
    }
  }

  return (
    <li className="space-y-1 py-2">
      <div className="flex items-center gap-2">
        <div className="min-w-0 flex-1 space-y-1">
          <p className="break-all">{t("Command ID")} · <code>{command.command_id}</code></p>
          <p className="text-muted-foreground">{t("Cleanup deadline")} · {new Date(command.deadline).toLocaleString(i18n.language)}</p>
        </div>
        <Button variant="outline" size="sm" disabled={disabled || cancelling}
          aria-label={`${label} ${command.command_id}`} onClick={() => void cancel()}>
          {label}
        </Button>
      </div>
      {request === "failed" && !cancelling && (
        <p role="alert" className="text-destructive">
          {cancelError || t("Could not cancel the command. Refresh and try again.")}
        </p>
      )}
    </li>
  );
}

function InstanceList() {
  const { t, i18n } = useTranslation();
  const [instances, setInstances] = useState<DockerInstance[]>();
  const [revision, setRevision] = useState(0);
  const [confirm, setConfirm] = useState<string>();
  const [saving, setSaving] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [failed, setFailed] = useState(false);
  const [writeError, setWriteError] = useState("");

  useEffect(() => {
    if (saving) return;
    const controller = new AbortController();
    let timer: number | undefined;
    let inFlight = false;

    function scheduleNext() {
      window.clearTimeout(timer);
      if (controller.signal.aborted || document.hidden) return;
      timer = window.setTimeout(() => {
        void load();
      }, 3000);
    }

    async function load() {
      if (controller.signal.aborted || inFlight) return;
      inFlight = true;
      setRefreshing(true);
      try {
        const items = await listDockerInstances(controller.signal);
        if (controller.signal.aborted) return;
        setInstances(items);
        setFailed(false);
        setConfirm((id) => items.some((item) => item.generation === id && canRebuild(item)) ? id : undefined);
      } catch {
        if (!controller.signal.aborted) setFailed(true);
      } finally {
        inFlight = false;
        if (!controller.signal.aborted) {
          setRefreshing(false);
          scheduleNext();
        }
      }
    }

    function handleVisibilityChange() {
      if (document.hidden) {
        window.clearTimeout(timer);
        timer = undefined;
      } else if (!controller.signal.aborted && !inFlight) {
        void load();
      }
    }

    document.addEventListener("visibilitychange", handleVisibilityChange);
    if (!document.hidden) {
      void load();
    }
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [revision, saving]);

  async function rebuild(id: string) {
    if (saving || failed || confirm !== id) return;
    setSaving(true);
    setWriteError("");
    try {
      await rebuildDockerInstance(id);
      setInstances((items) => items?.map((item) => item.generation === id ? { ...item, status: "releasing" } : item));
    } catch (caught: unknown) {
      setWriteError(
        caught instanceof Error && caught.message.trim()
          ? caught.message
          : t("Cannot rebuild this instance. Refresh and check whether it is idle."),
      );
    } finally {
      setSaving(false);
      setConfirm(undefined);
      setRevision((value) => value + 1);
    }
  }

  return (
    <DialogContent className="sm:max-w-xl">
      <DialogHeader>
        <div className="flex items-center gap-2 pr-8">
          <DialogTitle>{t("Docker instances")}</DialogTitle>
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            disabled={saving}
            aria-label={t("Refresh instances")}
            onClick={() => {
              setWriteError("");
              setRevision((value) => value + 1);
            }}
          >
            <RefreshCw
              aria-hidden="true"
              className={refreshing ? "animate-spin motion-reduce:animate-none" : undefined}
            />
          </Button>
        </div>
        <DialogDescription>{t("Each run has its own container. Workspace files are shared.")}</DialogDescription>
      </DialogHeader>
      {failed && <p role="alert" className="text-sm text-destructive">{t("Cannot load Docker instances.")}</p>}
      {writeError && <p role="alert" className="text-sm text-destructive">{writeError}</p>}
      {!failed && !instances && (
        <div role="status" className="flex items-center justify-center gap-2 py-6 text-sm text-muted-foreground">
          <Spinner aria-hidden="true" className="size-4 motion-reduce:animate-none" />
          <span>{t("Loading…")}</span>
        </div>
      )}
      {!failed && instances?.length === 0 && <p className="py-6 text-center text-sm text-muted-foreground">{t("No Docker instances in use")}</p>}
      {instances && instances.length > 0 && (
        <ScrollArea className="min-w-0 [&_[data-slot=scroll-area-viewport]]:max-h-[55dvh]">
          <ul className="divide-y divide-border">
            {instances.map((item) => (
              <li key={item.generation} className="space-y-2 py-3 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={item.status === "running" ? "default" : "secondary"}>{t(labels[item.status])}</Badge>
                  <span className="min-w-0 flex-1 truncate font-mono" title={item.run_id}>{t("Run {{id}}", { id: item.run_id })}</span>
                  {canRebuild(item) && confirm !== item.generation && (
                    <Button variant="outline" size="sm" disabled={failed || saving}
                      onClick={() => { setWriteError(""); setConfirm(item.generation); }}>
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
                    {item.deadline && <p className="text-muted-foreground">{t("Cleanup deadline")} · {new Date(item.deadline).toLocaleString(i18n.language)}</p>}
                  </>
                )}
                {confirm === item.generation && canRebuild(item) && (
                  <div className="space-y-2 rounded-md border border-destructive-border bg-destructive-muted p-3 text-destructive">
                    <p>{t("Temporary files and background processes will be removed. The next command creates a new container.")}</p>
                    <div className="flex justify-end gap-2">
                      <Button variant="ghost" size="sm" disabled={saving} onClick={() => setConfirm(undefined)}>{t("Cancel")}</Button>
                      <Button variant="destructive" size="sm" disabled={saving || failed} onClick={() => void rebuild(item.generation)}>
                        {t("Confirm rebuild")}
                      </Button>
                    </div>
                  </div>
                )}
              </li>
            ))}
          </ul>
        </ScrollArea>
      )}
    </DialogContent>
  );
}
