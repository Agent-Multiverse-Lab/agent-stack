import { useState } from "react";
import {
  ChevronRight, Circle, GitBranch, LoaderCircle, Maximize2, MessageCircleQuestion,
  Minimize2, Network, PanelRightClose, Play, RefreshCw, Square, X,
} from "lucide-react";
import { cn } from "cn";

import { controlCooperationTree, type SessionMember } from "@/api/cooperation";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useTranslation } from "@/i18n";
import { hasActiveTurn, memberStatus, type Cooperation } from "../hooks/useCooperation";
import { MemberConversation } from "./MemberConversation";

function MemberIcon({ member }: { member: SessionMember }) {
  if (member.pending_interaction) return <MessageCircleQuestion className="size-4 text-primary" />;
  if (member.status === "running") return <LoaderCircle className="size-4 animate-spin text-primary motion-reduce:animate-none" />;
  if (member.parent_thread_id) return <GitBranch className="size-4 text-muted-foreground" />;
  return <Circle className="size-3 fill-current text-muted-foreground" />;
}

function MemberList({ tree }: { tree: Cooperation }) {
  const { t } = useTranslation();
  const [changing, setChanging] = useState(false);
  const [error, setError] = useState("");
  const working = tree.members.some(hasActiveTurn);
  const pending = tree.members.some((m) => m.has_pending_input);

  async function control(stop: boolean) {
    setChanging(true);
    setError("");
    try {
      await controlCooperationTree(tree.root, stop, crypto.randomUUID());
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("Request failed"));
    } finally {
      tree.refresh();
      setChanging(false);
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex min-h-12 items-center justify-between gap-2 px-3">
        <span className="text-xs font-medium text-muted-foreground">
          {tree.stopped ? t("Stopped") : t("{{count}} sessions", { count: tree.members.length })}
        </span>
        {tree.stopped ? (
          <Button size="sm" variant="outline" disabled={changing || working} onClick={() => void control(false)}>
            <Play />{t("Continue all queues")}
          </Button>
        ) : (working || pending) && (
          <Button size="sm" variant="destructive" disabled={changing} onClick={() => void control(true)}>
            <Square />{t("Stop all")}
          </Button>
        )}
      </div>
      {error && <p role="alert" className="px-3 py-2 text-xs text-destructive">{error}</p>}
      <ul className="min-h-0 flex-1 space-y-1 overflow-y-auto px-2 pb-4">
        {tree.members.map((member) => {
          const isRoot = member.thread_id === tree.root;
          const depth = Math.max(0, member.path.split("/").length - 2);
          return (
            <li key={member.thread_id} style={{ paddingInlineStart: Math.min(depth, 6) * 14 }}>
              <Button variant="ghost" title={member.path}
                className="h-auto w-full min-w-0 justify-start gap-2.5 px-2.5 py-2.5 text-left"
                onClick={() => isRoot ? tree.close() : tree.open(member.thread_id)}>
                <MemberIcon member={member} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium">{isRoot ? t("Main session") : member.name}</span>
                  <span className="block truncate text-xs text-muted-foreground">{member.path}</span>
                </span>
                <span className={cn("max-w-[45%] truncate text-xs",
                  member.pending_interaction ? "text-primary" : "text-muted-foreground")}>
                  {t(memberStatus(member))}
                </span>
                {!isRoot && <ChevronRight className="size-3.5 text-muted-foreground" />}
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
  const selected = tree.opened.some((m) => m.thread_id === tree.selected) ? tree.selected : tree.root;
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
            <TabsTrigger value={tree.root} className="h-full border-b-2 border-transparent px-1.5 text-xs data-active:border-primary">
              {t("Session tree")}
            </TabsTrigger>
            {tree.opened.map((member) => (
              <div key={member.thread_id} className="flex h-full items-center gap-0.5">
                <TabsTrigger value={member.thread_id} title={member.path}
                  className="h-full max-w-36 border-b-2 border-transparent px-1.5 text-xs data-active:border-primary">
                  <span className="truncate">{member.name}</span>
                  {member.pending_interaction && <MessageCircleQuestion className="size-3.5 shrink-0 text-primary" />}
                </TabsTrigger>
                <Button size="icon-xs" variant="ghost" aria-label={t("Close {{name}}", { name: member.name })}
                  onClick={() => tree.closeTab(member.thread_id)}>
                  <X />
                </Button>
              </div>
            ))}
          </TabsList>
        </div>
        <TabsContent value={tree.root} className="min-h-0">
          <MemberList tree={tree} />
        </TabsContent>
        {tree.opened.map((member) => (
          <TabsContent key={member.thread_id} value={member.thread_id} keepMounted className="min-h-0">
            <MemberConversation tree={tree} member={member} active={tree.visible && selected === member.thread_id} />
          </TabsContent>
        ))}
      </Tabs>
    </aside>
  );
}
