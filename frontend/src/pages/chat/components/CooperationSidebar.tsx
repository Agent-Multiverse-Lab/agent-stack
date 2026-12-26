import { useState } from "react";
import {
  ChevronRight, Circle, GitBranch, LoaderCircle, Maximize2, MessageCircleQuestion,
  Minimize2, Network, PanelRightClose, Play, RefreshCw, Square, X,
} from "lucide-react";
import { cn } from "cn";

import { controlCooperationTree, type CooperationSession } from "@/api/cooperation";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useTranslation } from "@/i18n";
import { hasActiveTurn, sessionStatus, type Cooperation } from "../hooks/useCooperation";
import { SessionWorkspace } from "./SessionWorkspace";

function SessionIcon({ session }: { session: CooperationSession }) {
  if (session.pending_interaction) return <MessageCircleQuestion className="size-4 text-primary" />;
  if (session.status === "running") return <LoaderCircle className="size-4 animate-spin text-primary motion-reduce:animate-none" />;
  if (session.parent_thread_id) return <GitBranch className="size-4 text-muted-foreground" />;
  return <Circle className="size-3 fill-current text-muted-foreground" />;
}

function SessionList({ tree }: { tree: Cooperation }) {
  const { t } = useTranslation();
  const [changing, setChanging] = useState(false);
  const [error, setError] = useState("");
  const [confirmStopAllOpen, setConfirmStopAllOpen] = useState(false);
  const working = tree.sessions.some(hasActiveTurn);
  const pending = tree.sessions.some((session) => session.has_pending_input);
  const paused = tree.sessions.some((session) => session.queue_paused && session.has_pending_input);

  async function control(stop: boolean) {
    setChanging(true);
    setError("");
    try {
      await controlCooperationTree(tree.currentId, stop, crypto.randomUUID());
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Request failed"));
    } finally {
      tree.refresh();
      setChanging(false);
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex min-h-12 flex-wrap items-center justify-between gap-2 px-3 py-1.5">
        <span className="text-xs font-medium text-muted-foreground">
          {tree.stopped ? t("Stopped") : t("{{count}} sessions", { count: tree.sessions.length })}
        </span>
        {(tree.stopped || paused) && (
          <Button size="sm" variant="outline" disabled={changing || (tree.stopped && working)} onClick={() => void control(false)}>
            <Play />{t("Continue all queues")}
          </Button>
        )}
        {!tree.stopped && (working || pending) && (
          <Button size="sm" variant="destructive" disabled={changing} onClick={() => setConfirmStopAllOpen(true)}>
            <Square />{t("Stop all")}
          </Button>
        )}
      </div>
      <Dialog open={confirmStopAllOpen} onOpenChange={(open) => { if (!changing) setConfirmStopAllOpen(open); }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("Stop all sessions?")}</DialogTitle>
            <DialogDescription>
              {t("This will stop all running sessions and pause queued requests across this collaboration tree.")}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="outline" disabled={changing} onClick={() => setConfirmStopAllOpen(false)}>
              {t("Cancel")}
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={changing}
              onClick={() => {
                setConfirmStopAllOpen(false);
                void control(true);
              }}
            >
              {t("Stop all")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      {error && <p role="alert" className="px-3 py-2 text-xs text-destructive">{error}</p>}
      <ul className="min-h-0 flex-1 space-y-1 overflow-y-auto px-2 pb-4">
        {tree.sessions.map((session) => {
          const isCurrent = session.thread_id === tree.currentId;
          const depth = Math.max(0, session.path.split("/").length - 2);
          return (
            <li key={session.thread_id} style={{ paddingInlineStart: Math.min(depth, 6) * 14 }}>
              <Button variant="ghost" title={session.path}
                className="h-auto w-full min-w-0 justify-start gap-2.5 px-2.5 py-2.5 text-left"
                onClick={() => isCurrent ? tree.close() : tree.open(session.thread_id)}>
                <SessionIcon session={session} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium">{isCurrent ? t("Current session") : session.name}</span>
                  <span className="block truncate text-xs text-muted-foreground">{session.path}</span>
                </span>
                <span className={cn("max-w-[45%] truncate text-xs",
                  session.pending_interaction ? "text-primary" : "text-muted-foreground")}>
                  {t(sessionStatus(session))}
                </span>
                {!isCurrent && <ChevronRight className="size-3.5 text-muted-foreground" />}
              </Button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export function CooperationSidebar({ tree }: { tree: Cooperation }) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const selected = tree.opened.some((m) => m.thread_id === tree.selected) ? tree.selected : tree.currentId;
  const display = expanded ? "w-full" : "w-full lg:w-[min(44%,32rem)]";
  if (!tree.visible && !tree.opened.length) return null;

  return (
    <aside aria-label={t("Collaboration")} hidden={!tree.visible}
      className={cn("fixed inset-0 z-50 flex h-full min-h-0 min-w-0 shrink-0 flex-col border-l bg-card text-card-foreground shadow-sm lg:static lg:z-auto", display)}>
      <div className="flex h-12 shrink-0 items-center gap-1 border-b px-3">
        <Network className="mr-1 size-4 text-primary" />
        <h2 className="flex-1 truncate text-sm font-medium">{t("Collaboration")}</h2>
        <Button variant="ghost" size="icon-sm" aria-label={t("Refresh sessions")} onClick={tree.refresh}>
          <RefreshCw />
        </Button>
        <Button variant="ghost" size="icon-sm" className="hidden lg:inline-flex"
          aria-label={t(expanded ? "Restore preview width" : "Expand preview")} onClick={() => setExpanded(!expanded)}>
          {expanded ? <Minimize2 /> : <Maximize2 />}
        </Button>
        <Button variant="ghost" size="icon-sm" aria-label={t("Close collaboration")} onClick={tree.close}>
          <PanelRightClose />
        </Button>
      </div>
      {tree.error && <div role="alert" className="px-3 py-2 text-xs text-destructive">
        {t(tree.error)}<Button variant="link" size="sm" onClick={tree.refresh}>{t("Retry")}</Button>
      </div>}
      <Tabs value={selected} onValueChange={(value) => tree.open(String(value))}
        className="min-h-0 min-w-0 flex-1 flex-col">
        <div className="shrink-0 overflow-x-auto border-b">
          <TabsList className="h-10 gap-1 px-3" aria-label={t("Session tabs")}>
            <TabsTrigger value={tree.currentId} className="h-full border-b-2 border-transparent px-1.5 text-xs data-active:border-primary">
              {t("Session tree")}
            </TabsTrigger>
            {tree.opened.map((session) => (
              <div key={session.thread_id} className="flex h-full items-center gap-0.5">
                <TabsTrigger value={session.thread_id} title={session.path}
                  className="h-full max-w-36 border-b-2 border-transparent px-1.5 text-xs data-active:border-primary">
                  <span className="truncate">{session.name}</span>
                  {session.pending_interaction && <MessageCircleQuestion className="size-3.5 shrink-0 text-primary" />}
                </TabsTrigger>
                <Button size="icon-xs" variant="ghost" aria-label={t("Close {{name}}", { name: session.name })}
                  onClick={() => tree.closeTab(session.thread_id)}>
                  <X />
                </Button>
              </div>
            ))}
          </TabsList>
        </div>
        <TabsContent value={tree.currentId} className="min-h-0">
          <SessionList tree={tree} />
        </TabsContent>
        {tree.opened.map((session) => (
          <TabsContent key={session.thread_id} value={session.thread_id} keepMounted className="min-h-0 min-w-0 flex-1 data-[hidden]:hidden">
            <SessionWorkspace embedded tree={tree} session={session} focused={tree.visible && selected === session.thread_id} />
          </TabsContent>
        ))}
      </Tabs>
    </aside>
  );
}
