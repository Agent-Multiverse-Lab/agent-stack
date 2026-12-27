import { Cpu, Mail, MessageCircle, Puzzle, Sigma, Users } from "lucide-react";
import { useState } from "react";

import type { DailyUsage, DashboardStats } from "@/api/dashboard";
import { Button } from "@/components/ui/button";
import { useTranslation } from "@/i18n";
import { cn } from "@/lib/utils";
import { StatsPanel } from "@/pages/dashboard/StatsPanel";
import { UserActivity } from "@/pages/dashboard/UserActivity";

const metrics = [
  ["model_calls", "Model calls"],
  ["tool_calls", "Tool calls"],
  ["total_tokens", "Reported tokens"],
  ["new_sessions", "New sessions"],
  ["active_users", "Active users"],
] as const;

export type Metric = typeof metrics[number][0];

type UsageProps = Pick<DashboardStats, "usage" | "agents"> & {
  metric: Metric;
  onMetricChange: (metric: Metric) => void;
};

function compactTokens(value: number, format: (value: number) => string) {
  if (value < 1_000_000) return format(value);
  const millions = value / 1_000_000;
  return `${millions.toFixed(millions >= 100 ? 0 : millions >= 10 ? 1 : 2)}M`;
}

export function UsageOverview({ usage, agents, metric, onMetricChange }: UsageProps) {
  const { t, i18n } = useTranslation();
  const number = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 2 }).format;
  const figures = { ...usage, tool_calls: usage.tools.total_calls };
  const reported = usage.reported_calls > 0;
  const missing = !reported && usage.model_calls > 0;
  const complete = usage.reported_calls === usage.model_calls;
  const tokens = metric === "total_tokens";
  const label = (key: Metric) => key === "total_tokens" && complete
    ? t("Total tokens") : t(metrics.find(([id]) => id === key)![1]);
  const metricValue = (key: Metric) => key === "total_tokens" && missing ? "—" : number(figures[key]);
  const headline = [
    [MessageCircle, t("Total sessions"), usage.total_sessions, "bg-selection text-selection-foreground"],
    [Mail, t("Messages"), usage.messages, "bg-success-muted text-success"],
    [Users, t("Total users"), usage.total_users, "bg-warning-muted text-warning"],
    [Cpu, t("Model calls"), usage.model_calls, "bg-selection text-selection-foreground"],
    [Puzzle, t("Tool calls"), usage.tools.total_calls, "bg-success-muted text-success"],
    [Sigma, label("total_tokens"), missing ? null : usage.total_tokens, "bg-chart-5/15 text-chart-5"],
  ] as const;

  const days = usage.daily;
  // A period's unique users cannot be added across days. The mean uses daily observations.
  const average = days.length ? days.reduce((sum, day) => sum + day[metric], 0) / days.length : null;
  const peak = Math.max(0, ...days.map((day) => day[metric]));
  const summary = (title: string, value: number | null) => {
    if (value === null || (tokens && missing)) return { label: title, value: "—" };
    return { label: title, value: tokens ? compactTokens(value, number) : number(value), exact: number(value) };
  };
  const maxSessions = Math.max(1, ...agents.map(({ sessions }) => sessions));

  return (
    <>
      <div className="col-span-full grid grid-cols-2 gap-2 @[560px]/dashboard:grid-cols-3 @[740px]/dashboard:gap-4 @[1150px]/dashboard:grid-cols-6">
        {headline.map(([Icon, title, value, color]) => (
          <div key={title} className="flex min-w-0 items-center gap-2 rounded-lg border bg-card p-3 @[740px]/dashboard:gap-3 @[740px]/dashboard:p-4">
            <span aria-hidden className={cn("grid size-9 shrink-0 place-items-center rounded-lg @max-[350px]/dashboard:hidden", color)}>
              <Icon className="size-[18px]" />
            </span>
            <dl className="flex min-w-0 flex-col-reverse gap-1">
              <dt className="text-xs font-medium text-muted-foreground">{title}</dt>
              <dd className="text-xl leading-tight font-bold wrap-anywhere @[560px]/dashboard:text-2xl" title={value == null ? undefined : number(value)}>
                {value == null ? "—" : Icon === Sigma ? compactTokens(value, number) : number(value)}
              </dd>
            </dl>
          </div>
        ))}
      </div>
      <StatsPanel
        title={t("Usage overview")}
        className="@[740px]/dashboard:col-span-2"
        controls={(
          <div role="group" aria-label={t("Daily metric")} className="flex min-w-0 flex-wrap gap-1">
            {metrics.map(([key]) => (
              <Button
                variant={key === metric ? "default" : "ghost"}
                size="sm"
                key={key}
                aria-pressed={key === metric}
                aria-label={`${label(key)} ${metricValue(key)}`}
                onClick={() => onMetricChange(key)}
                className="h-7 rounded aria-[pressed=false]:text-muted-foreground"
              >
                {label(key)}
              </Button>
            ))}
          </div>
        )}
        metrics={[
          summary(label(metric), figures[metric]),
          summary(t(tokens && !complete ? "Reported daily average" : "Daily average"), average),
          summary(t(tokens && !complete ? "Reported daily peak" : "Daily peak"), days.length ? peak : null),
        ]}
        note={(
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <strong className={cn("inline-flex items-center gap-1 font-medium", !complete && "text-warning")}>
              {tokens && !complete && peak > 0 && <span aria-hidden className="h-1 w-3 rounded-full bg-warning" />}
              {!usage.model_calls ? t("No model calls") : !reported ? t("No usage reported")
                : complete ? t("Fully reported") : t("Partial reporting")}
            </strong>
            <span>{t("Token usage reported for {{reported}} of {{calls}} calls", { reported: number(usage.reported_calls), calls: number(usage.model_calls) })}</span>
            {reported && (
              <span title={t("{{input}} input · {{output}} output", { input: number(usage.input_tokens), output: number(usage.output_tokens) })}>
                {t("{{input}} input · {{output}} output", {
                  input: compactTokens(usage.input_tokens, number), output: compactTokens(usage.output_tokens, number),
                })}
              </span>
            )}
          </div>
        )}
      >
        <DailyChart key={metric} days={days} metric={metric} label={label(metric)} peak={peak} />
      </StatsPanel>
      <UserActivity usage={usage} />
      <StatsPanel
        title={t("New sessions by agent · Top 8")}
        metrics={[
          { label: t("Total sessions"), value: number(usage.total_sessions) },
          { label: t("New sessions"), value: number(usage.new_sessions) },
          { label: t("Messages"), value: number(usage.messages) },
        ]}
      >
        {!agents.length && <p className="text-sm text-muted-foreground">{t("No new sessions in this period.")}</p>}
        <ol className="grid gap-3">
          {agents.map(({ name, sessions }, index) => (
            <li key={index}>
              <div className="mb-1.5 flex items-center justify-between gap-3 text-[13px]">
                <span title={name ?? undefined} className="truncate">{name ?? t("Unknown agent")}</span>
                <strong className="font-semibold">{number(sessions)}</strong>
              </div>
              <div className="h-1.5 overflow-hidden rounded-full bg-secondary">
                <div className="h-full rounded-full bg-chart-1" style={{ width: `${100 * sessions / maxSessions}%` }} />
              </div>
            </li>
          ))}
        </ol>
      </StatsPanel>
    </>
  );
}

function DailyChart({ days, metric, label, peak }: { days: DailyUsage[]; metric: Metric; label: string; peak: number }) {
  const { t, i18n } = useTranslation();
  const [index, setIndex] = useState(days.length - 1);
  const selected = days[index];
  const tokens = metric === "total_tokens";
  const reported = selected && (!tokens || selected.reported_calls > 0);
  const format = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 2 }).format;
  const short = new Intl.NumberFormat(i18n.language, { notation: "compact", maximumFractionDigits: 1 }).format;
  const axis = (value: number) => tokens ? compactTokens(value, format) : short(value);
  const detail = selected && `${selected.date} · ${reported ? format(selected[metric]) : t("No usage reported")}`;
  const coverage = tokens && selected && t("Token usage reported for {{reported}} of {{calls}} calls", {
    reported: format(selected.reported_calls), calls: format(selected.model_calls),
  });
  const intervals = Math.min(3, Math.max(1, days.length - 1));
  const ticks = days.length < 2 ? [0] : Array.from({ length: intervals + 1 }, (_, i) => Math.round(i * (days.length - 1) / intervals));

  return (
    <div className="min-w-0">
      <div className="mb-5 flex flex-wrap items-center justify-between gap-1">
        <h3 className="text-sm font-medium">{t("{{metric}} by day", { metric: label })}</h3>
        {peak > 0 && (
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs font-medium text-primary">
            <span>{detail}</span>
            {coverage && (
              <span
                title={coverage}
                className={selected.reported_calls < selected.model_calls ? "text-warning" : "text-muted-foreground"}
              >
                {selected.model_calls ? coverage : t("No model calls")}
              </span>
            )}
          </div>
        )}
      </div>
      {!peak ? (
        <p className="grid h-44 place-items-center text-sm text-muted-foreground">
          {!tokens || !days.some((day) => day.model_calls) ? t("No activity in this period.")
            : days.some((day) => day.reported_calls) ? t("Reported token usage is zero.") : t("No usage reported")}
        </p>
      ) : (
        <div className="grid grid-cols-[auto_1fr] gap-x-3 text-xs text-muted-foreground">
          <div className="flex h-44 flex-col justify-between text-right">
            <span className="-translate-y-1/2">{axis(peak)}</span>
            {peak > 1 && <span>{axis(peak / 2)}</span>}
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
            className="relative flex h-44 items-end border-y outline-none before:absolute before:inset-x-0 before:top-1/2 before:border-t before:border-border focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            {days.map((day, i) => (
              <div
                key={day.date}
                className={cn("relative flex h-full min-w-0 flex-1 cursor-crosshair items-end justify-center", i === index && "bg-selection/60")}
                onPointerEnter={() => setIndex(i)}
                onPointerDown={() => setIndex(i)}
              >
                <span
                  className={cn("w-3/4 max-w-9 bg-chart-1", i === index && "bg-primary", day[metric] > 0 && "min-h-px")}
                  style={{ height: `${100 * day[metric] / peak}%` }}
                />
                {tokens && day.reported_calls < day.model_calls && (
                  <span aria-hidden className="absolute -bottom-1.5 h-1 w-3/4 max-w-9 rounded-full bg-warning" />
                )}
              </div>
            ))}
          </div>
          <div className="col-start-2 mt-2 flex justify-between">
            {ticks.map((i) => <span key={i}>{days[i].date.slice(5)}</span>)}
          </div>
        </div>
      )}
    </div>
  );
}
