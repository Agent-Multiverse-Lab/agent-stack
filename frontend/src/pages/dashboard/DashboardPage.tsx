import { RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { Navigate, useSearchParams } from "react-router";

import { ApiError } from "@/api/client";
import { getDashboardStats, type DashboardStats } from "@/api/dashboard";
import { ThemeToggle } from "@/components/common/ThemeToggle";
import { Button } from "@/components/ui/button";
import { Empty, EmptyTitle } from "@/components/ui/empty";
import { Spinner } from "@/components/ui/spinner";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAuth } from "@/context/AuthContext";
import { useTranslation } from "@/i18n";
import { SettingsFeedback } from "@/layouts/MainLayout/components/SettingsFeedback";
import { KnowledgeOverview } from "@/pages/dashboard/KnowledgeOverview";
import { ToolOverview } from "@/pages/dashboard/ToolOverview";
import { type Metric, UsageOverview } from "@/pages/dashboard/UsageOverview";

export default function DashboardPage() {
  const { user } = useAuth();
  return user?.is_admin ? <Dashboard key={user.uid} /> : <Navigate to="/" replace />;
}

function Dashboard() {
  const { t } = useTranslation();
  const [search, setSearch] = useSearchParams();
  const tab = search.get("tab") === "feedback" ? "feedback" : "overview";
  const [days, setDays] = useState(14);
  const [metric, setMetric] = useState<Metric>("model_calls");
  const [result, setResult] = useState<DashboardStats | "failed" | "forbidden">();

  useEffect(() => {
    if (tab !== "overview" || result) return;
    const controller = new AbortController();
    getDashboardStats(days, controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) setResult(data);
      },
      (error: unknown) => {
        if (!controller.signal.aborted) {
          setResult(error instanceof ApiError && error.status === 403 ? "forbidden" : "failed");
        }
      },
    );
    return () => controller.abort();
  }, [days, result, tab]);

  if (result === "forbidden") return <Navigate to="/" replace />;

  return (
    <Tabs
      value={tab}
      onValueChange={(value) => {
        const next = new URLSearchParams(search);
        if (value === "feedback") next.set("tab", "feedback");
        else next.delete("tab");
        setSearch(next, { replace: true });
      }}
      className="@container/dashboard h-full min-h-0 bg-muted text-foreground"
    >
      <header className="flex min-h-12 shrink-0 flex-wrap items-center gap-x-3 gap-y-2 border-b bg-card px-2 py-2 @sm/dashboard:px-(--page-padding)">
        <h1 className="text-[16px] font-semibold @max-[398px]/dashboard:sr-only">{t("Dashboard")}</h1>
        <TabsList aria-label={t("Dashboard")} className="max-w-full flex-wrap justify-start gap-0.5 @sm/dashboard:border-l @sm/dashboard:border-input @sm/dashboard:pl-3">
          <TabsTrigger value="overview" className="h-7 rounded-md px-2.5 font-medium @max-[398px]/dashboard:px-1 @max-[398px]/dashboard:text-xs hover:bg-accent data-active:bg-secondary data-active:text-foreground">
            {t("System overview")}
          </TabsTrigger>
          <TabsTrigger value="feedback" className="h-7 rounded-md px-2.5 font-medium @max-[398px]/dashboard:px-1 @max-[398px]/dashboard:text-xs hover:bg-accent data-active:bg-secondary data-active:text-foreground">
            {t("Answer feedback")}
          </TabsTrigger>
        </TabsList>
        {tab === "overview" && (
          <div className="ml-auto flex min-w-0 flex-wrap items-center gap-2 @max-[740px]/dashboard:order-last @max-[740px]/dashboard:w-full @max-[740px]/dashboard:justify-between @max-[380px]/dashboard:gap-0.5">
            {result && result !== "failed" && (
              <span className="hidden text-xs text-muted-foreground tabular-nums @[980px]/dashboard:inline">
                {result.start_date} – {result.end_date} UTC
              </span>
            )}
            <div role="group" aria-label={t("Date range")} className="flex flex-wrap gap-1">
              {[7, 14, 30, 90].map((value) => (
                <Button
                  key={value}
                  size="sm"
                  variant={days === value ? "default" : "ghost"}
                  aria-pressed={days === value}
                  className="h-7 rounded px-1.5 aria-[pressed=false]:text-muted-foreground @max-[380px]/dashboard:px-1"
                  onClick={() => {
                    if (value === days) return;
                    setResult(undefined);
                    setDays(value);
                  }}
                >
                  {t("{{count}} days", { count: value })}
                </Button>
              ))}
            </div>
            <Button variant="ghost" size="icon-sm" aria-label={t("Refresh statistics")} disabled={!result} onClick={() => setResult(undefined)}>
              <RefreshCw aria-hidden className={!result ? "motion-safe:animate-spin" : ""} />
            </Button>
          </div>
        )}
        <div className={tab === "feedback" ? "ml-auto" : "@max-[740px]/dashboard:ml-auto"}><ThemeToggle /></div>
      </header>
      <TabsContent value="feedback" className="min-h-0 overflow-y-auto p-(--page-padding)">
        <div className="mx-auto max-w-5xl rounded-lg border bg-card p-(--page-padding)">
          <SettingsFeedback />
        </div>
      </TabsContent>
      <TabsContent value="overview" keepMounted className="min-h-0 overflow-y-auto px-3 py-3 tabular-nums @sm/dashboard:px-(--page-padding)">
        {!result ? (
          <Empty role="status" className="text-muted-foreground">
            <Spinner className="size-5 motion-reduce:animate-none" aria-hidden />
            <EmptyTitle>{t("Loading...")}</EmptyTitle>
          </Empty>
        ) : result === "failed" ? (
          <Empty role="alert">
            <EmptyTitle>{t("Unable to load dashboard statistics.")}</EmptyTitle>
            <Button variant="outline" onClick={() => setResult(undefined)}>{t("Retry")}</Button>
          </Empty>
        ) : (
          <div className="grid min-w-0 grid-cols-1 gap-3 @[740px]/dashboard:grid-cols-2 @[740px]/dashboard:gap-4 @[1080px]/dashboard:grid-cols-3">
            <span className="col-span-full text-xs text-muted-foreground @[980px]/dashboard:hidden">
              {result.start_date} – {result.end_date} UTC
            </span>
            <UsageOverview usage={result.usage} agents={result.agents} metric={metric} onMetricChange={setMetric} />
            <ToolOverview tools={result.usage.tools} />
            <KnowledgeOverview knowledge={result.knowledge} />
          </div>
        )}
      </TabsContent>
    </Tabs>
  );
}
