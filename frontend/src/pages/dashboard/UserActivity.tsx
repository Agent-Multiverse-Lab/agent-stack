import { useState } from "react";

import type { UsageStats } from "@/api/dashboard";
import { useTranslation } from "@/i18n";
import { cn } from "@/lib/utils";
import { StatsPanel } from "@/pages/dashboard/StatsPanel";

const levels = ["bg-secondary", "bg-primary/20", "bg-primary/40", "bg-primary/70", "bg-primary"];

export function UserActivity({ usage }: { usage: UsageStats }) {
  const { t, i18n } = useTranslation();
  const [selected, setSelected] = useState(usage.daily.at(-1));
  const number = new Intl.NumberFormat(i18n.language).format;
  const weekday = new Intl.DateTimeFormat(i18n.language, { weekday: "short", timeZone: "UTC" });
  const days = usage.daily;
  const peak = Math.max(0, ...days.map((day) => day.active_users));
  // The API buckets are UTC dates. Keep Monday in column one in every time zone.
  const start = days.length ? Date.parse(days[0].date) : 0;
  const offset = (new Date(start).getUTCDay() + 6) % 7;

  return (
    <StatsPanel
      title={t("User activity")}
      metrics={[
        { label: t("Total users"), value: number(usage.total_users) },
        { label: t("New users"), value: number(usage.new_users) },
        { label: t("Active users"), value: number(usage.active_users) },
      ]}
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-1">
        <h3 className="text-sm font-medium">{t("Daily active users")}</h3>
        {selected && (
          <span className="text-xs text-muted-foreground">{selected.date} · {number(selected.active_users)}</span>
        )}
      </div>
      {!days.length ? <p className="text-muted-foreground">{t("No activity in this period.")}</p> : (
        <>
          <div className="mb-1 grid grid-cols-7 gap-1 text-center text-[11px] text-muted-foreground" aria-hidden>
            {Array.from({ length: 7 }, (_, i) => (
              <span key={i}>{weekday.format(start + (i - offset) * 86_400_000)}</span>
            ))}
          </div>
          <ol
            aria-label={t("Daily active users")}
            className="grid grid-cols-7 gap-1"
            onPointerLeave={() => setSelected(days.at(-1))}
          >
            {days.map((day, index) => {
              const level = peak ? Math.ceil(4 * day.active_users / peak) : 0;
              const detail = `${day.date} · ${number(day.active_users)}`;
              return (
                <li
                  key={day.date}
                  title={detail}
                  className={cn(
                    "flex items-center justify-center rounded text-xs hover:ring-1 hover:ring-ring",
                    days.length > 30 ? "h-3" : "h-8",
                    levels[level],
                    level === 4 && "text-primary-foreground",
                  )}
                  style={index ? undefined : { gridColumnStart: offset + 1 }}
                  onPointerEnter={() => setSelected(day)}
                  onPointerDown={() => setSelected(day)}
                >
                  <span className="sr-only">{detail}</span>
                  {days.length <= 30 && <span aria-hidden>{day.date.slice(8)}</span>}
                </li>
              );
            })}
          </ol>
          {peak > 0 && (
            <div aria-hidden className="mt-3 flex items-center justify-end gap-1 text-[11px] text-muted-foreground">
              <span>0</span>
              {levels.map((level) => <span key={level} className={cn("size-3 rounded-sm", level)} />)}
              <span>{number(peak)}</span>
            </div>
          )}
        </>
      )}
    </StatsPanel>
  );
}
