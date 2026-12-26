import { useCallback, useEffect, useEffectEvent, useRef, useState } from "react";
import { MessageSquare, Search, X } from "lucide-react";
import { useNavigate } from "react-router";
import { listThreads } from "@/api/thread";
import type { ThreadMetadataResponse } from "@/api/thread";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/spinner";
import { useTranslation } from "@/i18n";

const SEARCH_DEBOUNCE_MS = 250;

export function SearchChat({
  open,
  close,
}: {
  open: boolean;
  close: () => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [threads, setThreads] = useState<ThreadMetadataResponse[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [cursor, setCursor] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const request = useRef(0);
  const debounceTimer = useRef<number | null>(null);

  const clearDebounce = useCallback(() => {
    if (debounceTimer.current !== null) {
      window.clearTimeout(debounceTimer.current);
      debounceTimer.current = null;
    }
  }, []);

  const fetchPage = useCallback(
    async (searchQuery: string, nextCursor?: string) => {
      clearDebounce();
      const current = ++request.current;
      setError("");
      if (nextCursor) setLoadingMore(true);
      else setLoading(true);
      try {
        const result = await listThreads({
          query: searchQuery.trim() || undefined,
          cursor: nextCursor,
          limit: 15,
        });
        if (request.current !== current) return;
        setThreads((previous) =>
          nextCursor ? [...previous, ...result.items] : result.items,
        );
        setCursor(
          result.has_more === false ? null : (result.next_cursor ?? null),
        );
      } catch (cause) {
        if (request.current !== current) return;
        if (!nextCursor) {
          setThreads([]);
          setCursor(null);
        }
        setError(
          cause instanceof Error
            ? cause.message
            : t("Session loading failed"),
        );
      } finally {
        if (request.current === current) {
          setLoading(false);
          setLoadingMore(false);
        }
      }
    },
    [clearDebounce, t],
  );

  const handleOpenState = useEffectEvent((isOpen: boolean) => {
    clearDebounce();
    if (isOpen) {
      void fetchPage("");
      return;
    }
    request.current += 1;
    setQuery("");
    setThreads([]);
    setError("");
    setCursor(null);
    setLoading(false);
    setLoadingMore(false);
  });

  useEffect(() => {
    const requestRef = request;
    handleOpenState(open);
    return () => {
      clearDebounce();
      requestRef.current += 1;
    };
  }, [open, clearDebounce]);

  function handleQueryChange(nextQuery: string) {
    setQuery(nextQuery);
    clearDebounce();
    debounceTimer.current = window.setTimeout(() => {
      debounceTimer.current = null;
      void fetchPage(nextQuery);
    }, SEARCH_DEBOUNCE_MS);
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) close();
      }}
    >
      <DialogContent
        showCloseButton={false}
        overlayClassName="z-[100]"
        className="z-[101] w-[640px] max-w-[90vw] gap-0 overflow-hidden rounded-2xl bg-popover p-0 text-foreground"
      >
        <DialogHeader className="sr-only">
          <DialogTitle>{t("Search sessions")}</DialogTitle>
          <DialogDescription>
            {t("Search and open a session.")}
          </DialogDescription>
        </DialogHeader>
        <div className="flex h-14 items-center gap-3 border-b border-border px-4">
          <Search className="size-5 shrink-0 text-muted-foreground" />
          <Input
            ref={input}
            value={query}
            onChange={(e) => handleQueryChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                void fetchPage(query);
              }
            }}
            placeholder={t("Search sessions")}
            aria-label={t("Search session")}
            className="h-full flex-1 border-0 bg-transparent text-base shadow-none focus-visible:ring-0"
          />
          {query && (
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label={t("Clear search")}
              onClick={() => {
                setQuery("");
                void fetchPage("");
                input.current?.focus();
              }}
            >
              <X size={16} />
            </Button>
          )}
          <DialogClose
            render={<Button variant="ghost" size="icon-sm" />}
            aria-label={t("Close")}
          >
            <X size={18} />
          </DialogClose>
        </div>
        <div className="max-h-[380px] min-h-[160px] overflow-y-auto overscroll-contain p-2">
          {loading ? (
            <div className="flex h-32 items-center justify-center gap-2 text-muted-foreground">
              <Spinner
                className="size-5 motion-reduce:animate-none"
                aria-hidden="true"
              />
              <span>{t("Searching sessions...")}</span>
            </div>
          ) : error && threads.length === 0 ? (
            <div
              role="alert"
              className="flex flex-col items-center justify-center gap-3 py-12 text-center"
            >
              <p className="text-sm text-destructive">{error}</p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void fetchPage(query)}
              >
                {t("Retry")}
              </Button>
            </div>
          ) : threads.length === 0 ? (
            <div className="py-16 text-center text-muted-foreground">
              {query.trim()
                ? t("No matching session titles found.")
                : t("No sessions")}
            </div>
          ) : (
            <div className="grid gap-1.5">
              {threads.map((item) => (
                <Button
                  key={item.thread_id}
                  type="button"
                  variant="ghost"
                  className="h-auto w-full justify-start gap-3.5 rounded-xl px-4 py-3.5 text-left text-base hover:bg-accent"
                  onClick={() => {
                    close();
                    navigate(`/c/${encodeURIComponent(item.thread_id)}`, { state: { projectId: item.project_id } });
                  }}
                >
                  <MessageSquare className="h-5 w-5 shrink-0 text-muted-foreground" />
                  <span className="truncate font-medium">
                    {item.title || t("Untitled Session")}
                  </span>
                </Button>
              ))}
              {error && (
                <div
                  role="alert"
                  className="flex items-center justify-center gap-2 pt-2 text-xs text-destructive"
                >
                  <span>{error}</span>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => void fetchPage(query, cursor ?? undefined)}
                  >
                    {t("Retry")}
                  </Button>
                </div>
              )}
              {cursor && !error && (
                <div className="pt-2 text-center">
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    disabled={loadingMore}
                    className="gap-2 rounded-md text-xs text-muted-foreground hover:bg-accent"
                    onClick={() => void fetchPage(query, cursor)}
                  >
                    {loadingMore
                      ? t("Loading more...")
                      : t("Load more sessions")}
                  </Button>
                </div>
              )}
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
