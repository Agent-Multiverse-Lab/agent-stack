import { useState } from "react";

import type { DailyUsage, DashboardStats } from "@/api/dashboard";
import { Button } from "@/components/ui/button";
import { useTranslation } from "@/i18n";
import { cn } from "@/lib/utils";

const metrics = [
  ["model_calls", "Model calls"],
  ["total_tokens", "Reported tokens"],
  ["tool_calls", "Tool calls"],
  ["new_sessions", "New sessions"],
  ["active_users", "Active users"],
] as const;

export type Metric = typeof metrics[number][0];

type UsageProps = Pick<DashboardStats, "usage" | "agents"> & {
  metric: Metric;
  onMetricChange: (metric: Metric) => void;
};

export function UsageOverview({ usage, agents, metric, onMetricChange }: UsageProps) {
  const { t, i18n } = useTranslation();
  const number = new Intl.NumberFormat(i18n.language).format;
  const figures = { ...usage, tool_calls: usage.tools.total_calls };
  const reported = usage.reported_calls > 0;
  const label = metrics.find(([key]) => metric === key)![1];
  const metricValue = (key: Metric) => key === "total_tokens" && !reported ? "—" : number(figures[key]);

  return (
    <section className="min-w-0" aria-label={t("Usage overview")}>
      <div className="flex flex-wrap items-baseline gap-x-5 gap-y-1">
        <h2 className="mr-auto text-base font-semibold">{t("Usage overview")}</h2>
        <span className="text-xs text-muted-foreground">{t("{{count}} messages", { count: usage.messages })}</span>
        <span className="text-xs text-muted-foreground">{t("{{count}} total sessions", { count: usage.total_sessions })}</span>
        <span className="text-xs text-muted-foreground">{t("{{total}} users ({{added}} new)", { total: number(usage.total_users), added: number(usage.new_users) })}</span>
      </div>
      <div className="mt-3 grid grid-cols-2 gap-1 rounded-lg bg-muted p-1 md:grid-cols-5" role="group" aria-label={t("Daily metric")}>
        {metrics.map(([key, title]) => (
          <Button
            variant="ghost"
            key={key}
            aria-pressed={key === metric}
            aria-label={`${t(title)} ${metricValue(key)}`}
            onClick={() => onMetricChange(key)}
            className={cn(
              "h-auto min-w-0 flex-col items-start gap-1 rounded-md px-3 py-2.5 lg:px-4",
              key === metric && "bg-selection text-selection-foreground hover:bg-selection hover:text-selection-foreground",
            )}
          >
            <span className="text-xs font-medium">{t(title)}</span>
            <span className="max-w-full truncate text-xl font-semibold lg:text-2xl" title={metricValue(key)}>
              {metricValue(key)}
            </span>
          </Button>
        ))}
      </div>
      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        <span>{t("Token usage reported for {{reported}} of {{calls}} calls", { reported: number(usage.reported_calls), calls: number(usage.model_calls) })}</span>
        {reported && <span>{t("{{input}} input · {{output}} output", { input: number(usage.input_tokens), output: number(usage.output_tokens) })}</span>}
      </div>
      <div className="mt-6 grid gap-6 lg:grid-cols-[minmax(0,2fr)_minmax(240px,1fr)]">
        <DailyChart key={metric} days={usage.daily} metric={metric} label={t(label)} />
        <div className="min-w-0">
          <h3 className="mb-3 text-sm font-semibold">{t("New sessions by agent · Top 8")}</h3>
          {!agents.length && <p className="text-sm text-muted-foreground">{t("No new sessions in this period.")}</p>}
          <ol className="grid gap-2">
            {agents.map(({ name, sessions }, index) => (
              <li key={index} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] items-center gap-3 text-[13px]">
                <span title={name ?? undefined} className="truncate">{name ?? t("Unknown agent")}</span>
                <span className="h-1.5 overflow-hidden rounded-full bg-secondary">
                  <span className="block h-full rounded-full bg-chart-1" style={{ width: `${100 * sessions / usage.new_sessions}%` }} />
                </span>
                <span className="min-w-8 text-right">{number(sessions)}</span>
              </li>
            ))}
          </ol>
        </div>
      </div>
    </section>
  );
}

function DailyChart({ days, metric, label }: { days: DailyUsage[]; metric: Metric; label: string }) {
  const { t, i18n } = useTranslation();
  const [index, setIndex] = useState(days.length - 1);
  const value = (day: DailyUsage) => metric === "total_tokens" && !day.reported_calls ? null : day[metric];
  const selected = value(days[index]);
  const peak = Math.max(...days.map((day) => day[metric]));
  const format = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 1 }).format;
  const average = days.reduce((sum, day) => sum + day[metric], 0) / days.length;
  const short = new Intl.NumberFormat(i18n.language, { notation: "compact", maximumFractionDigits: 1 }).format;
  const detail = `${days[index].date} · ${selected === null ? t("No usage reported") : format(selected)}`;

  return (
    <div className="min-w-0">
      <div className="mb-5 flex flex-wrap items-center justify-between gap-1">
        <h3 className="text-sm font-semibold">{t("{{metric}} by day", { metric: label })}</h3>
        {peak > 0 && (
          <span className="text-xs text-muted-foreground">
            {t("Daily average {{mean}} · Peak {{peak}}", { mean: format(average), peak: format(peak) })}
          </span>
        )}
        {peak > 0 && <span className="text-xs font-medium text-primary">{detail}</span>}
      </div>
      {peak === 0 ? (
        <p className="grid h-36 place-items-center rounded-md bg-muted text-sm text-muted-foreground">
          {metric !== "total_tokens" ? t("No activity in this period.")
            : days.some((day) => day.reported_calls) ? t("Reported token usage is zero.") : t("No usage reported")}
        </p>
      ) : (
        <div className="grid grid-cols-[auto_1fr] gap-x-3 text-xs text-muted-foreground">
          <div className="flex h-36 flex-col justify-between text-right">
            <span className="-translate-y-1/2">{short(peak)}</span>
            {peak > 1 && <span>{short(peak / 2)}</span>}
            <span className="translate-y-1/2">0</span>
          </div>
          <div
            role="slider"
            tabIndex={0}
            aria-label={t("Inspect daily values")}
            aria-valuemin={1}
            aria-valuemax={days.length}
            aria-valuenow={index + 1}
            aria-valuetext={detail}
            onKeyDown={(event) => {
              const positions: Record<string, number> = {
                ArrowRight: index + 1, ArrowUp: index + 1, ArrowLeft: index - 1, ArrowDown: index - 1,
                Home: 0, End: days.length - 1,
              };
              if (!(event.key in positions)) return;
              event.preventDefault();
              setIndex(Math.min(days.length - 1, Math.max(0, positions[event.key])));
            }}
            className="relative flex h-36 items-end border-y outline-none before:absolute before:inset-x-0 before:top-1/2 before:border-t before:border-dashed focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            {days.map((day, i) => (
              <div
                key={day.date}
                className="relative flex h-full min-w-0 flex-1 cursor-crosshair items-end justify-center"
                onPointerEnter={() => setIndex(i)}
                onPointerDown={() => setIndex(i)}
              >
                <span
                  className={cn("w-3/4 max-w-9 rounded-t-sm bg-chart-1/70", i === index && "bg-primary", day[metric] > 0 && "min-h-px")}
                  style={{ height: `${100 * day[metric] / peak}%` }}
                />
              </div>
            ))}
          </div>
          <div className="col-start-2 mt-2 flex justify-between">
            {[0, 1, 2, 3].map((i) => <span key={i}>{days[Math.round(i * (days.length - 1) / 3)].date.slice(5)}</span>)}
          </div>
        </div>
      )}
    </div>
  );
}
