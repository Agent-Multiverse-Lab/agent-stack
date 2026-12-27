import { useEffect, useState } from "react";
import { ExternalLink, RefreshCw } from "lucide-react";

import type { SandboxDisk, SandboxInstance, SandboxSettingsClient, SandboxStatus } from "@/api/sandbox-settings";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { FieldDescription, FieldError } from "@/components/ui/field";
import { useTranslation } from "@/i18n";

const states = {
  idle: "Idle", running: "Running", paused: "Sleeping", creating: "Creating...", pausing: "Pausing",
  resuming: "Resuming", releasing: "Releasing container", failed: "Failed", unknown: "Unknown state",
} as const;
const scopes = { run: "Docker", user: "Personal", "user-agent": "Agent", workdir: "Project folder" } as const;

function size(bytes: number) {
  return bytes >= 1024 ** 3 ? (bytes / 1024 ** 3).toFixed(1) + " GiB" : Math.ceil(bytes / 1024 ** 2) + " MiB";
}

function SleepTimer({ deadline }: { deadline: number }) {
  const { t } = useTranslation();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const remaining = Math.ceil((deadline - now) / 1000);
  if (remaining <= 0) return null;
  const time = Math.floor(remaining / 60) + ":" + String(remaining % 60).padStart(2, "0");
  return <span className="text-xs text-muted-foreground tabular-nums">{t("Sleeps in {{time}}", { time })}</span>;
}

export function UserSandboxStatus({ client }: { client: SandboxSettingsClient }) {
  const { t } = useTranslation();
  const [status, setStatus] = useState<SandboxStatus>();
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [receivedAt, setReceivedAt] = useState(0);
  const [failed, setFailed] = useState(false);
  const [operation, setOperation] = useState<"disk" | "rebuild">();
  const [notice, setNotice] = useState<"error" | "released">();
  const [confirm, setConfirm] = useState<string>();
  const [disk, setDisk] = useState<Record<string, SandboxDisk>>({});

  useEffect(() => {
    if (operation) return;
    const controller = new AbortController();
    let timer: number;
    async function load() {
      setLoading(true);
      try {
        const value = await client.status(controller.signal);
        if (controller.signal.aborted) return;
        setReceivedAt(Date.now());
        setStatus(value);
        setFailed(value.unavailable);
        setConfirm((id) => !value.busy && !value.unavailable && value.instances.some((item) =>
          item.generation === id && ["running", "paused", "failed"].includes(item.state),
        ) ? id : undefined);
      } catch {
        if (controller.signal.aborted) return;
        setFailed(true);
        setStatus(undefined);
        setConfirm(undefined);
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          timer = window.setTimeout(() => void load(), 15000);
        }
      }
    }
    void load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [client, refresh, operation]);

  const disabled = loading || Boolean(operation) || failed || status?.busy;
  async function manage(instance: SandboxInstance, action: "disk" | "rebuild") {
    const id = instance.generation;
    if (disabled || (action === "rebuild" && confirm !== id)) return;
    setOperation(action);
    setNotice(undefined);
    setConfirm(undefined);
    try {
      if (action === "disk") {
        const value = await client.disk(id);
        setDisk((current) => ({ ...current, [id]: value }));
      } else {
        await client.rebuild(id);
        setNotice("released");
      }
    } catch {
      setNotice("error");
    } finally {
      setOperation(undefined);
      setLoading(true);
      setRefresh((n) => n + 1);
    }
  }

  return (
    <section aria-label={t("Runtime")} className="space-y-2 text-sm">
      <div className="flex items-center gap-2">
        <h3 className="font-semibold">{t("Runtime")}</h3>
        {status && <Badge variant="outline">{status.provider === "cube" ? "Cube" : "Docker"}</Badge>}
        <Button size="icon-sm" variant="ghost" aria-label={t("Refresh instances")} className="ml-auto"
          disabled={loading || Boolean(operation)} onClick={() => {
            setNotice(undefined);
            setRefresh((n) => n + 1);
          }}>
          <RefreshCw className={loading ? "motion-safe:animate-spin" : ""} />
        </Button>
      </div>
      {loading && !status && <FieldDescription>{t("Loading…")}</FieldDescription>}
      {failed && <FieldError>{t("Cannot read environment status. Refresh to try again.")}</FieldError>}
      {operation && <p role="status">{t(operation === "disk" ? "Checking disk usage…" : "Releasing environment…")}</p>}
      {notice === "error" && <FieldError>{t("Operation could not be confirmed. Refresh before trying again.")}</FieldError>}
      {notice === "released" && <p role="status">{t("Released. Your next command creates a new environment.")}</p>}
      {status && (
        <>
          <FieldDescription>
            {t(status.provider === "cube"
              ? "Environments are reused only with the same workspace and skills."
              : "Each run has a temporary container. Workspace files are kept.")}
          </FieldDescription>
          {!failed && !status.instances.length && <p>{t("No environment created yet.")}</p>}
          <ul className="divide-y divide-border">
            {status.instances.map((item) => {
              const id = item.generation;
              const usage = disk[id];
              const persistent = status.provider === "cube";
              const ready = item.state === "running" || item.state === "paused";
              return (
                <li key={id} className="space-y-2 py-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge aria-live="polite" variant={item.state === "failed" ? "destructive" : "secondary"}>{t(states[item.state])}</Badge>
                    {!status.busy && item.idle_seconds_left != null && (
                      <SleepTimer deadline={receivedAt + item.idle_seconds_left * 1000} />
                    )}
                    <span className="mr-auto">{t(scopes[item.scope])} · <code>{id.slice(0, 8)}</code></span>
                    {persistent && (
                      <>
                        <Button size="sm" variant="outline" disabled={disabled || !ready} onClick={() => void manage(item, "disk")}>
                          {t("Check disk usage")}
                        </Button>
                        <Button size="sm" variant="ghost" disabled={disabled || (!ready && item.state !== "failed")}
                          onClick={() => setConfirm(id)}>{t("Rebuild")}</Button>
                      </>
                    )}
                  </div>
                  {item.state === "paused" && <FieldDescription>{t("Checking disk usage wakes the environment.")}</FieldDescription>}
                  {usage && <FieldDescription>{t("System disk at last check · {{used}} used · {{free}} available", {
                    used: size(usage.used_bytes), free: size(usage.available_bytes),
                  })}</FieldDescription>}
                  {confirm === id && (
                    <div className="space-y-2 rounded-lg border border-destructive-border p-3">
                      <p>{t("Rebuilding removes installed software and home files. Workspace files and skills are kept. The next command creates a new environment.")}</p>
                      <div className="flex justify-end gap-2">
                        <Button variant="ghost" onClick={() => setConfirm(undefined)}>{t("Cancel")}</Button>
                        <Button variant="destructive" disabled={disabled} onClick={() => void manage(item, "rebuild")}>
                          {t("Confirm rebuild")}
                        </Button>
                      </div>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
          {status.busy && status.provider === "cube" && <FieldDescription>{t("Wait for active runs and cleanup to finish before managing environments.")}</FieldDescription>}
          {status.active_operations > 0 && <FieldDescription>{t("Active or pending commands · {{total}}", { total: status.active_operations })}</FieldDescription>}
          {status.active_runs.map((run) => (
            <div key={run.id} className="flex flex-wrap items-center justify-between gap-2">
              <span>{t(run.status === "cancel_requested" ? "Cancelling" : run.status === "pending" ? "Queued" : "Running")}</span>
              <a className="inline-flex items-center gap-1 text-primary hover:underline" target="_blank" rel="noopener noreferrer"
                href={"/c/" + encodeURIComponent(run.thread_id)}>
                {t("View chat")} <ExternalLink className="size-3.5" />
              </a>
            </div>
          ))}
        </>
      )}
    </section>
  );
}
