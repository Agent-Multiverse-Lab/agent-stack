import { useContext, useEffect, useRef, useState } from "react";
import { Copy, Download, RefreshCw } from "lucide-react";
import { useParams } from "react-router";
import { toast } from "sonner";

import type { UserResponse } from "@/api/auth";
import { getDiagnostics, type Diagnostics, type TraceEvent } from "@/api/diagnostics";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { ChatDiagnostics } from "@/context/ChatDiagnostics";
import { useTranslation } from "@/i18n";

const tabs = ["Request logs", "Runtime settings", "Current session", "Browser storage", "Test prompts"] as const;
const levels = ["INFO", "WARN", "ERROR"] as const;
const prompts = [
  ["Knowledge", "Basic", "List the available knowledge bases and describe what each one covers."],
  ["Knowledge", "Advanced", "Find two sources for the last answer. Quote the relevant lines and identify any contradictions."],
  ["Workspace", "Basic", "List the top-level folders in this workspace without changing any files."],
  ["Workspace", "Advanced", "Compare two Markdown files in this workspace and summarize differences in a table."],
  ["Tools", "Basic", "List the available tools and group them by purpose without invoking them."],
  ["Tools", "Advanced", "Plan a task for two agents and ask me for approval before taking any action."],
] as const;

function formatEvent(row: TraceEvent) {
  return [row.time, row.level, row.status, row.method, row.route, row.duration_ms + " ms"].join("  ");
}

function download(text: string) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  link.download = "am-requests.log";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function useCopy() {
  const { t } = useTranslation();
  return async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(t("Copied"));
    } catch {
      toast.error(t("Could not copy details"));
    }
  };
}

function RequestLog({ events, query }: { events: TraceEvent[]; query: string }) {
  const { t } = useTranslation();
  const copy = useCopy();
  const [hidden, setHidden] = useState<string[]>([]);
  const [wrap, setWrap] = useState(true);
  const [follow, setFollow] = useState(true);
  const [cleared, setCleared] = useState("");
  const viewport = useRef<HTMLDivElement>(null);
  const rows = events.filter((row) =>
    row.time > cleared && !hidden.includes(row.level) && formatEvent(row).toLowerCase().includes(query),
  );
  const content = rows.map(formatEvent).join("\n");
  useEffect(() => {
    if (follow && viewport.current) viewport.current.scrollTop = viewport.current.scrollHeight;
  }, [content, follow, wrap]);

  return (
    <>
      <div className="flex flex-wrap items-center gap-1.5">
        {levels.map(level => (
          <Button key={level} size="xs" variant={hidden.includes(level) ? "ghost" : "secondary"}
            aria-pressed={!hidden.includes(level)}
            onClick={() => setHidden(prev => prev.includes(level) ? prev.filter(v => v !== level) : [...prev, level])}>
            {level}
          </Button>
        ))}
        <span className="text-xs text-muted-foreground">{rows.length} / {events.length}</span>
        <Button variant="ghost" size="xs" aria-pressed={wrap} onClick={() => setWrap(!wrap)}>{t("Wrap lines")}</Button>
        <Button variant="ghost" size="xs" aria-pressed={follow} onClick={() => setFollow(!follow)}>{t("Follow latest")}</Button>
      </div>
      <div ref={viewport} className="h-[clamp(12rem,32dvh,32rem)] min-w-0 overflow-auto rounded-md border bg-muted/40 p-2 font-mono text-xs leading-5"
        onScroll={({ currentTarget: box }) => setFollow(box.scrollTop + box.clientHeight >= box.scrollHeight - 4)}>
        {rows.map((row, i) => (
          <div key={row.time + i} className="group flex w-max min-w-full items-start gap-2 border-b border-dashed py-1 last:border-0 hover:bg-muted"
            style={{ width: wrap ? "100%" : undefined }}>
            <Button variant="ghost" size="icon-xs" aria-label={t("Copy entry {{number}}", { number: i + 1 })}
              onClick={() => void copy(formatEvent(row))}><Copy /></Button>
            <span className={row.level === "ERROR" ? "text-destructive" : row.level === "WARN" ? "font-semibold" : ""}
              style={{ whiteSpace: wrap ? "pre-wrap" : "pre", overflowWrap: "anywhere" }}>{formatEvent(row)}</span>
          </div>
        ))}
        {!rows.length && <span>{t("No matching records")}</span>}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={!content} onClick={() => void copy(content)}><Copy />{t("Copy visible records")}</Button>
        <Button size="sm" variant="outline" disabled={!content} onClick={() => download(content)}><Download />{t("Download")}</Button>
        <Button size="sm" variant="ghost" disabled={!events.length} onClick={() => setCleared(events.at(-1)?.time ?? "")}>{t("Clear view")}</Button>
      </div>
      <p className="text-xs text-muted-foreground">{t("Up to 500 matched requests from this API process. Paths use route templates.")}</p>
    </>
  );
}

function BrowserStorage({ uid, query }: { uid: string; query: string }) {
  const { t } = useTranslation();
  const copy = useCopy();
  const [pending, confirm] = useState<string | null>(null);
  const [, refresh] = useState(0);
  const keys = ["am-language", "am-theme", "am.display-name." + uid];
  let entries: [string, string | null][];
  try {
    entries = keys.filter(key => key.toLowerCase().includes(query)).map(key => [key, localStorage.getItem(key)]);
  } catch {
    return <p role="alert">{t("Browser storage unavailable.")}</p>;
  }
  function remove(key: string) {
    try {
      localStorage.removeItem(key);
      window.dispatchEvent(new Event("am-account-name"));
    } catch {
      toast.error(t("Could not reset preference."));
    }
    confirm(null);
  }
  return (
    <>
      <p className="text-sm text-muted-foreground">{t("Only interface preferences are shown. Reload to apply theme and language resets.")}</p>
      {entries.map(([key, value]) => (
        <div key={key} className="flex flex-wrap items-center gap-2 border-b py-2">
          <div className="min-w-0 flex-1 [overflow-wrap:anywhere]"><code>{key}</code><p>{value ?? "—"}</p></div>
          {pending === key ? <>
            <Button size="sm" variant="ghost" onClick={() => confirm(null)}>{t("Cancel")}</Button>
            <Button size="sm" variant="destructive" onClick={() => remove(key)}>{t("Confirm reset")}</Button>
          </> : <Button size="sm" variant="outline" disabled={value === null} onClick={() => confirm(key)}>{t("Reset")}</Button>}
        </div>
      ))}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" onClick={() => void copy(JSON.stringify(Object.fromEntries(entries), null, 2))}>{t("Copy visible records")}</Button>
        <Button variant="outline" size="sm" onClick={() => refresh(n => n + 1)}>{t("Read again")}</Button>
        <Button variant="ghost" size="sm" onClick={() => window.location.reload()}>{t("Reload page")}</Button>
      </div>
    </>
  );
}

function Cases({ query }: { query: string }) {
  const { t } = useTranslation();
  const copy = useCopy();
  const [category, setCategory] = useState("All");
  const [difficulty, setDifficulty] = useState("All");
  const rows = prompts.filter(([group, level, text]) => (category === "All" || category === group) &&
    (difficulty === "All" || difficulty === level) && t(text).toLowerCase().includes(query));
  return <>
    {[["All", "Knowledge", "Workspace", "Tools"], ["All", "Basic", "Advanced"]].map((choices, i) => (
      <div key={i} className="flex flex-wrap gap-1" role="group" aria-label={t(i ? "Difficulty" : "Category")}>
        {choices.map(v => <Button key={v} variant={(i ? difficulty : category) === v ? "secondary" : "ghost"}
          aria-pressed={(i ? difficulty : category) === v} size="sm" onClick={() => (i ? setDifficulty : setCategory)(v)}>{t(v)}</Button>)}
      </div>
    ))}
    {!rows.length && <span>{t("No matching records")}</span>}
    {rows.map(([group, level, text]) => <div key={text} className="flex items-center gap-3 border-t pt-3">
      <div className="flex-1"><p className="text-xs text-muted-foreground">{t(group)} · {t(level)}</p><p>{t(text)}</p></div>
      <Button size="icon-sm" variant="outline" aria-label={t("Copy") + " " + t(text)} onClick={() => void copy(t(text))}><Copy /></Button>
    </div>)}
  </>;
}

export function SettingsDiagnostics({ user }: { user: UserResponse }) {
  const { t } = useTranslation();
  const { threadId } = useParams();
  const copy = useCopy();
  const debug = useContext(ChatDiagnostics);
  const [tab, select] = useState<typeof tabs[number]>("Request logs");
  const [query, search] = useState("");
  const [auto, toggle] = useState(false);
  const [tick, refresh] = useState(0);
  const [snapshot, setSnapshot] = useState<Diagnostics | null>(null);
  const [failed, setFailed] = useState(false);
  const [loading, setLoading] = useState(false);
  const needle = query.trim().toLowerCase();
  const settings = tab === "Runtime settings" ? snapshot?.settings : {
    uid: user.uid, email: user.email, is_admin: user.is_admin, created_at: user.created_at ?? "—", thread_id: threadId ?? "—",
  };
  const visible = Object.entries(settings ?? {}).filter(([k, v]) => (k + " " + v).toLowerCase().includes(needle));
  const polling = tab === "Request logs" && auto;
  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    async function read() {
      setLoading(true);
      try {
        const result = await getDiagnostics(controller.signal);
        if (!controller.signal.aborted) {
          setSnapshot(result);
          setFailed(false);
          if (polling) timer = window.setTimeout(read, 5000);
        }
      } catch {
        if (!controller.signal.aborted) {
          setSnapshot(null);
          setFailed(true);
          toggle(false);
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void read();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [tick, polling]);

  return <div className="grid min-w-0 grid-cols-1 gap-3 text-sm">
    <div className="flex flex-wrap items-center gap-2">
      <Switch size="sm" aria-label={t("Expand message details")} checked={debug.enabled} onCheckedChange={debug.change} />
      <span>{t("Expand message details")}</span>
      {snapshot && <span className="ml-auto text-xs text-muted-foreground">{new Date(snapshot.sampled_at).toLocaleTimeString()}</span>}
      <Button size="sm" variant="outline" disabled={loading} onClick={() => refresh(n => n + 1)}><RefreshCw />{t("Refresh")}</Button>
    </div>
    {failed && <p role="alert" className="text-destructive">{t("Could not load diagnostics. Refresh to retry.")}</p>}
    <div className="flex flex-wrap gap-1 border-b pb-2">
      {tabs.map(v => <Button key={v} size="sm" variant={tab === v ? "secondary" : "ghost"} aria-pressed={tab === v}
        onClick={() => { select(v); search(""); }}>{t(v)}</Button>)}
    </div>
    <div className="flex flex-wrap items-center gap-2">
      <Input className="min-w-32 flex-1" aria-label={t("Filter diagnostics")} placeholder={t("Filter diagnostics")}
        value={query} onChange={e => search(e.target.value)} />
      {tab === "Request logs" && <Button size="sm" variant={auto ? "secondary" : "outline"} aria-pressed={auto}
        onClick={() => toggle(!auto)}>{t("Refresh every 5s")}</Button>}
    </div>
    {tab === "Request logs" && <RequestLog events={snapshot?.events ?? []} query={needle} />}
    {(tab === "Runtime settings" || tab === "Current session") && <>
      <dl className="divide-y text-sm">
        {visible.map(([key, value]) => <div key={key} className="grid gap-2 py-2 [overflow-wrap:anywhere] @md:grid-cols-2">
          <dt className="font-mono text-muted-foreground">{key}</dt><dd>{String(value)}</dd>
        </div>)}
      </dl>
      {!visible.length && <span>{t("No matching records")}</span>}
      <Button variant="outline" size="sm" className="justify-self-start" disabled={!visible.length}
        onClick={() => void copy(JSON.stringify(Object.fromEntries(visible), null, 2))}><Copy />{t("Copy visible records")}</Button>
    </>}
    {tab === "Browser storage" && <BrowserStorage uid={user.uid} query={needle} />}
    {tab === "Test prompts" && <Cases query={needle} />}
  </div>;
}
