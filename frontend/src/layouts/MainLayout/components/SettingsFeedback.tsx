import { useEffect, useState } from "react";
import { RefreshCw, ThumbsDown, ThumbsUp } from "lucide-react";

import { listAnswerFeedback, type AnswerFeedback, type FeedbackRating } from "@/api/answer-feedback";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useTranslation } from "@/i18n";

const filters = [
  { rating: undefined, label: "All" },
  { rating: "like", label: "Positive" },
  { rating: "dislike", label: "Negative" },
] as const;

export function SettingsFeedback() {
  const { t } = useTranslation();
  const [query, setQuery] = useState<{ rating?: FeedbackRating; before?: number }>({});
  const [items, setItems] = useState<AnswerFeedback[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");

  useEffect(() => {
    const controller = new AbortController();
    listAnswerFeedback({ ...query, signal: controller.signal }).then((page) => {
      if (controller.signal.aborted) return;
      setItems((previous) => query.before ? [...previous, ...page.items] : page.items);
      setNext(page.next_before);
      setStatus("ready");
    }).catch(() => {
      if (!controller.signal.aborted) setStatus("error");
    });
    return () => controller.abort();
  }, [query]);

  function load(rating?: FeedbackRating, before?: number) {
    if (!before) setItems([]);
    setStatus("loading");
    setQuery({ rating, before });
  }

  return (
    <div className="grid min-w-0 gap-3">
      <p className="text-xs text-muted-foreground">{t("Only ratings and comments submitted by users are shown.")}</p>
      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label={t("Filter by rating")} className="flex gap-1">
          {filters.map(({ rating, label }) => (
            <Button
              key={label}
              size="sm"
              variant={rating === query.rating ? "secondary" : "ghost"}
              aria-pressed={rating === query.rating}
              onClick={() => load(rating)}
            >
              {t(label)}
            </Button>
          ))}
        </div>
        <span role="status" className="ml-auto text-xs text-muted-foreground">
          {status === "loading" ? t("Loading…") : t("{{count}} shown", { count: items.length })}
        </span>
        <Button variant="outline" size="sm" onClick={() => load(query.rating)} disabled={status === "loading"}>
          <RefreshCw aria-hidden="true" />
          {t("Refresh")}
        </Button>
      </div>
      {items.length > 0 && (
        <ul className="min-w-0 divide-y divide-border border-y border-border">
          {items.map(({ rating, reason }, index) => (
            <li key={index} className="flex items-start gap-3 py-3 @max-[360px]:flex-col">
              <Badge variant={rating === "like" ? "success" : "outline"}>
                {rating === "like" ? <ThumbsUp aria-hidden="true" /> : <ThumbsDown aria-hidden="true" />}
                {t(rating === "like" ? "Positive" : "Negative")}
              </Badge>
              {reason
                ? <p className="min-w-0 text-sm leading-6 wrap-anywhere whitespace-pre-wrap">{reason}</p>
                : <span className="text-sm text-muted-foreground">{t("No comment")}</span>}
            </li>
          ))}
        </ul>
      )}
      {status === "ready" && !items.length && (
        <p className="py-6 text-center text-sm text-muted-foreground">
          {t(query.rating ? "No matching feedback." : "No feedback yet.")}
        </p>
      )}
      {status === "error" && (
        <div role="alert" className="flex items-center gap-2 text-sm text-destructive">
          {t("Unable to load feedback.")}
          <Button variant="outline" size="sm" onClick={() => load(query.rating, query.before)}>{t("Retry")}</Button>
        </div>
      )}
      {status === "ready" && next !== null && (
        <Button className="justify-self-center" variant="outline" onClick={() => load(query.rating, next)}>
          {t("Load more")}
        </Button>
      )}
    </div>
  );
}
