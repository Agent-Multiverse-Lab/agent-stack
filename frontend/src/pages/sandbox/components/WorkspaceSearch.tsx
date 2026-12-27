import { useEffect, useRef, useState } from "react";
import { Search } from "lucide-react";

import { searchMentionFiles, type MentionFile } from "@/api/mention-search";
import folderIcon from "@/assets/folder.svg";
import { FileTypeIcon } from "@/components/common/FileTypeIcon";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/spinner";
import { useTranslation } from "@/i18n";

export function WorkspaceSearch({ onOpen }: { onOpen: (path: string, isDirectory: boolean) => void }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [matches, setMatches] = useState<MentionFile[] | null>(null);
  const [error, setError] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const results = useRef<HTMLDivElement>(null);
  const term = query.trim();

  useEffect(() => {
    if (!open || !term) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      // Omitting both IDs searches the signed-in user's full workspace.
      void searchMentionFiles(term, undefined, controller.signal).then((items) => {
        if (!controller.signal.aborted) setMatches(items);
      }).catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : t("Search failed"));
      });
    }, 220);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [open, term, t]);

  function changeQuery(value: string) {
    if (value.trim() !== term) {
      setMatches(null);
      setError("");
    }
    setQuery(value);
  }

  function select(item: MentionFile) {
    setOpen(false);
    onOpen(item.path.replace(/\/$/, ""), item.is_dir);
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { setOpen(next); if (next) changeQuery(""); }}>
      <DialogTrigger render={<Button variant="outline" className="rounded-md px-2 @min-[560px]:px-3" />}
        aria-label={t("Search workspace files")} title={t("Search workspace files")}>
        <Search />
        <span className="hidden @min-[560px]:inline">{t("Search")}</span>
      </DialogTrigger>
      <DialogContent className="w-[calc(100%-2rem)] max-w-xl" initialFocus={input}>
        <DialogHeader>
          <DialogTitle>{t("Search workspace files")}</DialogTitle>
          <DialogDescription>{t("Find files and folders by name or path in your personal workspace.")}</DialogDescription>
        </DialogHeader>
        <Input ref={input} maxLength={256} value={query} onChange={(event) => changeQuery(event.target.value)}
          aria-label={t("Search workspace files")} placeholder={t("Search workspace files")}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing || !matches?.length) return;
            if (event.key === "Enter") select(matches[0]);
            if (event.key === "ArrowDown") {
              event.preventDefault();
              results.current?.querySelector("button")?.focus();
            }
          }} />
        {term && (
          <div ref={results} className="max-h-[50dvh] min-w-0 overflow-auto" aria-label={t("Search results")}
            onKeyDown={(event) => {
              if (!["ArrowUp", "ArrowDown"].includes(event.key)) return;
              event.preventDefault();
              const row = event.target as HTMLElement;
              if (event.key === "ArrowUp") ((row.previousElementSibling as HTMLElement) ?? input.current)?.focus();
              else (row.nextElementSibling as HTMLElement | null)?.focus();
            }}>
            {error ? <p role="alert" className="text-sm text-destructive">{error}</p>
              : !matches ? <div role="status" className="flex items-center justify-center gap-2 py-4 text-muted-foreground"><Spinner />{t("Searching…")}</div>
              : !matches.length ? <p role="status" className="py-4 text-center text-muted-foreground">{t("No matching files")}</p>
              : matches.map((item) => (
                <Button key={item.path} variant="ghost" title={item.path} onClick={() => select(item)}
                  className="h-auto w-full justify-start gap-3 p-2 text-left focus-visible:ring-inset">
                  {item.is_dir ? <img src={folderIcon} alt="" className="size-4" /> : <FileTypeIcon name={item.name} className="size-4" />}
                  <span className="min-w-0">
                    <span className="block truncate">{item.name}</span>
                    <span className="block truncate text-xs font-normal text-muted-foreground">{item.path}</span>
                  </span>
                </Button>
              ))}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
