import type { ToolStats } from "@/api/dashboard";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useTranslation } from "@/i18n";

export function ToolOverview({ tools }: { tools: ToolStats }) {
  const { t, i18n } = useTranslation();
  const number = new Intl.NumberFormat(i18n.language).format;
  const rate = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 1 }).format;

  return (
    <section className="min-w-0" aria-labelledby="dashboard-tools">
      <h2 id="dashboard-tools" className="text-base font-semibold">{t("Tool usage")}</h2>
      <dl className="my-3 grid grid-cols-3 gap-2 text-xs text-muted-foreground">
        <div>
          <dt>{t("Total calls")}</dt>
          <dd className="mt-1 text-lg font-semibold text-foreground">{number(tools.total_calls)}</dd>
        </div>
        <div>
          <dt>{t("Failed")}</dt>
          <dd className="mt-1 text-lg font-semibold text-foreground">{number(tools.failed_calls)}</dd>
        </div>
        <div>
          <dt>{t("Success rate")}</dt>
          <dd className="mt-1 text-lg font-semibold text-foreground">{tools.total_calls ? rate(tools.successful_calls / tools.total_calls) : "—"}</dd>
        </div>
      </dl>
      {tools.top.length ? (
        <Table className="text-[13px] [&_td]:px-2 [&_td]:py-2 [&_th]:h-8 [&_th]:px-2 [&_th]:text-xs">
          <TableHeader>
            <TableRow>
              <TableHead>{t("Top 10 tools")}</TableHead>
              <TableHead className="text-right">{t("Calls")}</TableHead>
              <TableHead className="text-right">{t("Failed")}</TableHead>
              <TableHead className="text-right">{t("Success rate")}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {tools.top.map((tool) => (
              <TableRow key={tool.name}>
                <TableCell className="max-w-44 truncate" title={tool.name}>{tool.name}</TableCell>
                <TableCell className="text-right">{number(tool.calls)}</TableCell>
                <TableCell className="text-right">{number(tool.failed_calls)}</TableCell>
                <TableCell className="text-right">{rate(tool.successful_calls / tool.calls)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      ) : <p className="text-sm text-muted-foreground">{t("No tool calls in this period.")}</p>}
    </section>
  );
}
