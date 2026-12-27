import type { ToolStats } from "@/api/dashboard";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useTranslation } from "@/i18n";
import { StatsPanel } from "@/pages/dashboard/StatsPanel";

export function ToolOverview({ tools }: { tools: ToolStats }) {
  const { t, i18n } = useTranslation();
  const number = new Intl.NumberFormat(i18n.language).format;
  const rate = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 1 }).format;
  const peak = Math.max(1, ...tools.top.map((tool) => tool.calls));

  return (
    <StatsPanel
      title={t("Tool usage")}
      metrics={[
        { label: t("Total calls"), value: number(tools.total_calls) },
        { label: t("Failed"), value: number(tools.failed_calls) },
        { label: t("Success rate"), value: tools.total_calls ? rate(tools.successful_calls / tools.total_calls) : "—" },
      ]}
    >
      {tools.top.length ? (
        <Table className="text-xs [&_td]:px-1 [&_td]:py-2 [&_th]:h-8 [&_th]:px-1 [&_th]:text-[11px] [&_th]:whitespace-nowrap @max-[260px]/panel:[&_th]:px-0.5 @max-[260px]/panel:[&_td]:px-0.5">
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
                <TableCell className="w-full max-w-px" title={tool.name}>
                  <div className="truncate">{tool.name}</div>
                  <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-secondary" aria-hidden>
                    <div className="h-full rounded-full bg-chart-1" style={{ width: `${100 * tool.calls / peak}%` }} />
                  </div>
                </TableCell>
                <TableCell className="text-right">{number(tool.calls)}</TableCell>
                <TableCell className="text-right">{number(tool.failed_calls)}</TableCell>
                <TableCell className="text-right">{tool.calls ? rate(tool.successful_calls / tool.calls) : "—"}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      ) : <p className="text-sm text-muted-foreground">{t("No tool calls in this period.")}</p>}
    </StatsPanel>
  );
}
