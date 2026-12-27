import { useEffect, useMemo, useState } from "react";

import { getAccountActivity, type AccountActivityResponse } from "@/api/auth";
import { getAccessToken } from "@/api/session";
import { Button } from "@/components/ui/button";
import { FieldDescription, FieldError } from "@/components/ui/field";
import { useTranslation } from "@/i18n";

type Days = AccountActivityResponse["daily_message_counts"];
const levels = ["bg-border", "bg-primary/25", "bg-primary/50", "bg-primary/75", "bg-primary"];
const moves: Record<string, number> = { ArrowUp: -1, ArrowDown: 1, ArrowLeft: -7, ArrowRight: 7 };

export function AccountActivity({ revision, accessToken }: { revision: number; accessToken: string }) {
  const { t } = useTranslation();
  const [days, setDays] = useState<Days | null>();
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!accessToken || getAccessToken() !== accessToken) {
      setDays(null);
      return;
    }
    const controller = new AbortController();
    setDays(undefined);
    getAccountActivity(controller.signal).then(({ daily_message_counts }) => {
      if (!controller.signal.aborted) {
        setDays(getAccessToken() === accessToken ? daily_message_counts : null);
      }
    }).catch(() => {
      if (!controller.signal.aborted) setDays(null);
    });
    return () => controller.abort();
  }, [accessToken, revision, attempt]);

  return (
    <section className="mt-6 grid gap-3" aria-labelledby="account-activity-title" aria-busy={days === undefined}>
      <div className="grid gap-1">
        <h3 id="account-activity-title" className="text-[16px] leading-snug font-semibold">{t("Message activity")}</h3>
        <FieldDescription>{t("User, model and tool messages over the last 365 days (Shanghai time).")}</FieldDescription>
      </div>
      {days === undefined && <FieldDescription role="status">{t("Loading…")}</FieldDescription>}
      {days === null && (
        <div className="flex items-center gap-2">
          <FieldError>{t("Unable to load message activity.")}</FieldError>
          <Button type="button" variant="outline" size="sm" onClick={() => setAttempt(attempt + 1)}>{t("Retry")}</Button>
        </div>
      )}
      {days && <ActivityCalendar days={days} />}
    </section>
  );
}

function ActivityCalendar({ days }: { days: Days }) {
  const { t, i18n } = useTranslation();
  const [hovered, setHovered] = useState<number>();
  const [focused, setFocused] = useState<number>();
  const active = hovered ?? focused;
  const total = days.reduce((sum, day) => sum + day.message_count, 0);
  const labels = useMemo(() => {
    const messages = (count: number) => count === 1 ? t("1 message") : t("{{count}} messages", { count });
    return {
      total: total ? messages(total) : t("No messages in the past year."),
      dates: days.map((day) => day.date + " · " + messages(day.message_count)),
    };
  }, [days, t, total]);
  if (!days.length) return <FieldDescription>{labels.total}</FieldDescription>;

  const peak = Math.max(1, ...days.map((day) => day.message_count));
  // Dates are already Shanghai calendar days. Use UTC only to avoid browser time zone shifts.
  const offset = (new Date(days[0].date).getUTCDay() + 6) % 7;
  const weeks = Math.ceil((days.length + offset) / 7);
  const month = new Intl.DateTimeFormat(i18n.resolvedLanguage, { month: "short", timeZone: "UTC" });
  const weekday = new Intl.DateTimeFormat(i18n.resolvedLanguage, { weekday: "short", timeZone: "UTC" });

  return (
    <div className="@container rounded-lg border border-border bg-card p-4 text-xs text-muted-foreground">
      <div aria-hidden="true" className="relative mb-1 ml-8 h-4 text-[11px] @max-[420px]:ml-0">
        {days.map(({ date }, index) => {
          const week = Math.floor((index + offset) / 7);
          if (!date.endsWith("-01") || week > weeks - 3) return null;
          return (
            <span key={date} className="absolute @max-[420px]:even:hidden" style={{ left: (100 * week / weeks) + "%" }}>
              {month.format(new Date(date))}
            </span>
          );
        })}
      </div>
      <div className="relative">
        <div aria-hidden="true" className="absolute inset-y-0 grid grid-rows-7 gap-0.5 text-[11px] leading-3 @max-[420px]:hidden">
          {[0, 2, 4].map((row) => (
            <span key={row} style={{ gridRowStart: row + 1 }}>
              {weekday.format(new Date(days[(row + 7 - offset) % 7]?.date ?? days[0].date))}
            </span>
          ))}
        </div>
        <ol
          aria-label={t("Daily message counts")}
          className="ml-8 grid grid-flow-col grid-rows-7 gap-0.5 @max-[420px]:ml-0 @max-[420px]:gap-px"
          onPointerLeave={() => setHovered(undefined)}
        >
          {days.map(({ date, message_count }, index) => (
            <li
              key={date}
              style={index === 0 ? { gridRowStart: offset + 1 } : undefined}
              className={`h-3 rounded-[2px] hover:ring-1 hover:ring-ring focus-visible:outline-ring ${levels[Math.ceil(4 * message_count / peak)]}`}
              tabIndex={index === (focused ?? days.length - 1) ? 0 : -1}
              onPointerEnter={() => setHovered(index)}
              onFocus={() => {
                setHovered(undefined);
                setFocused(index);
              }}
              onBlur={() => setFocused(undefined)}
              onKeyDown={(event) => {
                const move = moves[event.key];
                if (!move) return;
                event.preventDefault();
                const target = event.currentTarget.parentElement?.children[index + move];
                if (target instanceof HTMLElement) target.focus();
              }}
            >
              <span className="sr-only">{labels.dates[index]}</span>
            </li>
          ))}
        </ol>
      </div>
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 tabular-nums">
        <span>{active === undefined ? labels.total : labels.dates[active]}</span>
        <div aria-hidden="true" className="flex items-center gap-1 text-[11px]">
          {t("Fewer")}
          {levels.map((level) => <span key={level} className={`size-2.5 rounded-[2px] ${level}`} />)}
          {t("More")}
        </div>
      </div>
    </div>
  );
}
