import { useState } from "react";

import type { KnowledgeStats } from "@/api/dashboard";
import { useTranslation } from "@/i18n";
import { cn } from "@/lib/utils";
import { StatsPanel } from "@/pages/dashboard/StatsPanel";

const colors = ["text-chart-1", "text-chart-2", "text-chart-3", "text-chart-4", "text-chart-5"];

function storageSize(bytes: number, language: string) {
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let unit = 0;
  while (bytes >= 1024 && unit < units.length - 1) {
    bytes /= 1024;
    unit++;
  }
  return `${bytes.toLocaleString(language, { maximumSignificantDigits: 4 })} ${units[unit]}`;
}

export function KnowledgeOverview({ knowledge }: { knowledge: KnowledgeStats }) {
  const { t, i18n } = useTranslation();
  const [highlight, setHighlight] = useState<string>();
  const number = new Intl.NumberFormat(i18n.language).format;
  const percent = new Intl.NumberFormat(i18n.language, { style: "percent", minimumFractionDigits: 1, maximumFractionDigits: 1 }).format;
  const files = Object.entries(knowledge.file_type_distribution).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const bases = Object.entries(knowledge.knowledge_bases_by_type).sort(([a], [b]) => a.localeCompare(b));
  const typeName = (name: string) => name === "Other" ? t("Other") : name;
  let offset = 0;
  const segments = files.map(([name, count], index) => {
    const share = knowledge.total_files ? count / knowledge.total_files : 0;
    const start = offset;
    offset += share;
    return { name, count, start, share, color: colors[index % colors.length] };
  });

  return (
    <StatsPanel
      title={t("Knowledge inventory")}
      metrics={[
        { label: t("Knowledge Bases"), value: number(knowledge.total_knowledge_bases) },
        { label: t("Files"), value: number(knowledge.total_files) },
        { label: t("Storage used"), value: storageSize(knowledge.total_storage_size, i18n.language) },
      ]}
      note={(
        <p className="mt-2 text-xs text-muted-foreground">
          {t("New knowledge bases {{bases}} · New files {{files}}", {
            bases: number(knowledge.new_knowledge_bases), files: number(knowledge.new_files),
          })}
        </p>
      )}
    >
      <h3 className="text-sm font-medium">{t("File types")}</h3>
      {segments.length && knowledge.total_files > 0 ? (
        <>
          <div aria-hidden className="relative mx-auto my-3 grid size-36 place-items-center">
            <svg viewBox="0 0 100 100" className="absolute inset-0 -rotate-90" fill="none">
              {segments.map(({ name, start, share, color }) => (
                <circle
                  key={name}
                  cx="50" cy="50" r="40" pathLength="1"
                  stroke="currentColor"
                  strokeWidth={highlight === name ? 14 : 11}
                  strokeDasharray={`${share} ${1 - share}`}
                  strokeDashoffset={-start}
                  className={cn(color, highlight && highlight !== name && "opacity-40")}
                />
              ))}
            </svg>
            <div className="max-w-20 text-center">
              <div className="truncate text-xs text-muted-foreground">{highlight ? typeName(highlight) : t("Files")}</div>
              <strong className="block truncate text-lg">{number(highlight ? knowledge.file_type_distribution[highlight] : knowledge.total_files)}</strong>
            </div>
          </div>
          <ul className="grid gap-2 text-[13px]">
            {segments.map(({ name, count, share, color }) => (
              <li
                key={name}
                className="flex items-center gap-2 rounded-sm focus-visible:outline-ring"
                tabIndex={0}
                onPointerEnter={() => setHighlight(name)}
                onPointerLeave={() => setHighlight(undefined)}
                onFocus={() => setHighlight(name)}
                onBlur={() => setHighlight(undefined)}
              >
                <span aria-hidden className={cn("size-2 shrink-0 rounded-sm bg-current", color)} />
                <span className="mr-auto truncate" title={typeName(name)}>{typeName(name)}</span>
                <span>{number(count)}</span>
                <span className="min-w-14 text-right text-muted-foreground">{share < 0.001 ? "<0.1%" : percent(share)}</span>
              </li>
            ))}
          </ul>
        </>
      ) : <p className="mt-2 text-sm text-muted-foreground">{t("No files in knowledge bases.")}</p>}
      <div className="mt-4 grid gap-1 text-xs text-muted-foreground">
        <p>{t("Published chunks")} · {number(knowledge.total_chunks)}</p>
        {bases.length > 0 && (
          <p>{t("Knowledge base types")} · {bases.map(([name, count]) => `${typeName(name)} ${number(count)}`).join(" · ")}</p>
        )}
      </div>
    </StatsPanel>
  );
}
