import type { KnowledgeStats } from "@/api/dashboard";
import { useTranslation } from "@/i18n";
import { cn } from "@/lib/utils";

const colors = ["bg-chart-1", "bg-chart-2", "bg-chart-3", "bg-chart-4", "bg-chart-5"];

function storageSize(bytes: number, language: string) {
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let unit = 0;
  while (bytes >= 1024 && unit < units.length - 1) {
    bytes /= 1024;
    unit++;
  }
  return `${bytes.toLocaleString(language, { maximumFractionDigits: 1 })} ${units[unit]}`;
}

export function KnowledgeOverview({ knowledge }: { knowledge: KnowledgeStats }) {
  const { t, i18n } = useTranslation();
  const number = new Intl.NumberFormat(i18n.language).format;
  const percent = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 1 }).format;
  const files = Object.entries(knowledge.file_type_distribution).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const bases = Object.entries(knowledge.knowledge_bases_by_type).sort(([a], [b]) => a.localeCompare(b));
  const typeName = (name: string) => name === "Other" ? t("Other") : name;

  return (
    <section className="min-w-0" aria-labelledby="dashboard-knowledge">
      <h2 id="dashboard-knowledge" className="text-base font-semibold">{t("Knowledge inventory")}</h2>
      <dl className="my-3 grid grid-cols-2 gap-2 text-xs text-muted-foreground sm:grid-cols-4">
        {[
          [t("Knowledge Bases"), number(knowledge.total_knowledge_bases)],
          [t("Files"), number(knowledge.total_files)],
          [t("Published chunks"), number(knowledge.total_chunks)],
          [t("Storage used"), storageSize(knowledge.total_storage_size, i18n.language)],
        ].map(([title, value]) => (
          <div key={title}>
            <dt>{title}</dt>
            <dd className="mt-1 text-lg font-semibold text-foreground">{value}</dd>
          </div>
        ))}
      </dl>
      <p className="text-xs text-muted-foreground">
        {t("New knowledge bases {{bases}} · New files {{files}}", {
          bases: number(knowledge.new_knowledge_bases), files: number(knowledge.new_files),
        })}
      </p>
      <h3 className="mt-5 text-sm font-medium">{t("File types")}</h3>
      {files.length ? (
        <>
          <div aria-hidden className="my-3 flex h-2.5 gap-px overflow-hidden rounded-full">
            {files.map(([name, count], index) => (
              <span key={name} className={colors[index % colors.length]} style={{ flex: count }} />
            ))}
          </div>
          <ul className="grid gap-2 text-[13px]">
            {files.map(([name, count], index) => (
              <li key={name} className="flex items-center gap-2">
                <span aria-hidden className={cn("size-2 rounded-sm", colors[index % colors.length])} />
                <span className="mr-auto">{typeName(name)}</span>
                <span>{number(count)}</span>
                <span className="min-w-14 text-right text-muted-foreground">
                  {count / knowledge.total_files < 0.001 ? "<0.1%" : percent(count / knowledge.total_files)}
                </span>
              </li>
            ))}
          </ul>
        </>
      ) : <p className="mt-2 text-sm text-muted-foreground">{t("No files in knowledge bases.")}</p>}
      {bases.length > 0 && (
        <p className="mt-4 text-xs text-muted-foreground">
          {t("Knowledge base types")} · {bases.map(([name, count]) => `${typeName(name)} ${number(count)}`).join(" · ")}
        </p>
      )}
    </section>
  );
}
