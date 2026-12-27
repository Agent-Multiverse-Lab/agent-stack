import { RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { Navigate } from "react-router";

import { ApiError } from "@/api/client";
import { getDashboardStats, type DashboardStats } from "@/api/dashboard";
import { Button } from "@/components/ui/button";
import { Empty, EmptyTitle } from "@/components/ui/empty";
import { Spinner } from "@/components/ui/spinner";
import { useAuth } from "@/context/AuthContext";
import { useTranslation } from "@/i18n";
import { cn } from "@/lib/utils";
import { KnowledgeOverview } from "@/pages/dashboard/KnowledgeOverview";
import { ToolOverview } from "@/pages/dashboard/ToolOverview";
import { type Metric, UsageOverview } from "@/pages/dashboard/UsageOverview";

export default function DashboardPage() {
  const { user } = useAuth();
  return user?.is_admin ? <Dashboard key={user.uid} /> : <Navigate to="/" replace />;
}

function Dashboard() {
  const { t } = useTranslation();
  const [days, setDays] = useState(14);
  const [metric, setMetric] = useState<Metric>("model_calls");
  const [revision, setRevision] = useState(0);
  const [result, setResult] = useState<DashboardStats | "failed" | "forbidden">();

  useEffect(() => {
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
  }, [days, revision]);

  function refresh() {
    setResult(undefined);
    setRevision((current) => current + 1);
  }

  if (result === "forbidden") return <Navigate to="/" replace />;

  return (
    <div className="flex h-full min-h-0 flex-col bg-background text-foreground">
      <header className="flex min-h-12 shrink-0 flex-wrap items-center gap-x-3 gap-y-2 border-b bg-card px-(--page-padding) py-2">
        <h1 className="text-[16px] font-semibold">{t("Dashboard")}</h1>
        <div role="group" aria-label={t("Date range")} className="order-last flex w-full gap-0.5 sm:order-none sm:w-auto sm:border-l sm:border-input sm:pl-3">
          {[7, 14, 30, 90].map((value) => (
            <Button
              key={value}
              variant="ghost"
              aria-pressed={days === value}
              className={cn(
                "h-7 flex-1 rounded-md px-2.5 text-[13px] font-medium text-muted-foreground",
                days === value && "bg-selection text-selection-foreground hover:bg-selection hover:text-selection-foreground",
              )}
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
        <div className="ml-auto flex items-center gap-2">
          {result && result !== "failed" && (
            <span className="text-xs text-muted-foreground tabular-nums">
              {result.start_date} – {result.end_date} UTC
            </span>
          )}
          <Button variant="ghost" size="icon-sm" aria-label={t("Refresh statistics")} disabled={!result} onClick={refresh}>
            <RefreshCw aria-hidden />
          </Button>
        </div>
      </header>
      {!result ? (
        <Empty role="status" className="text-muted-foreground">
          <Spinner className="size-5 motion-reduce:animate-none" aria-hidden />
          <EmptyTitle>{t("Loading...")}</EmptyTitle>
        </Empty>
      ) : result === "failed" ? (
        <Empty role="alert">
          <EmptyTitle>{t("Unable to load dashboard statistics.")}</EmptyTitle>
          <Button variant="outline" onClick={refresh}>{t("Retry")}</Button>
        </Empty>
      ) : (
        <div className="min-h-0 flex-1 overflow-y-auto px-(--page-padding) py-5 tabular-nums">
          <div className="mx-auto grid max-w-[1440px] gap-6">
            <UsageOverview usage={result.usage} agents={result.agents} metric={metric} onMetricChange={setMetric} />
            <div className="grid gap-6 border-t pt-5 lg:grid-cols-2">
              <ToolOverview tools={result.usage.tools} />
              <KnowledgeOverview knowledge={result.knowledge} />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
