import type { ReactNode } from "react";

import { Card } from "@/components/ui/card";
import { cn } from "@/lib/utils";

type StatsPanelProps = {
  title: string;
  metrics: { label: string; value: string; exact?: string }[];
  controls?: ReactNode;
  note?: ReactNode;
  className?: string;
  children: ReactNode;
};

export function StatsPanel({ title, controls, metrics, note, className, children }: StatsPanelProps) {
  return (
    <Card role="region" aria-label={title} className={cn("@container/panel min-w-0 gap-0 px-3 pt-0 pb-4 @sm/dashboard:px-(--page-padding)", className)}>
      <div className="flex min-h-[52px] flex-wrap items-center justify-between gap-x-3 gap-y-2 py-3">
        <h2 className="text-[15px] font-semibold">{title}</h2>
        {controls}
      </div>
      <div className="mb-4 border-b pb-4">
        <dl className="grid gap-2 @[260px]/panel:grid-cols-3">
          {metrics.map(({ label, value, exact }) => (
            <div key={label} className="flex min-w-0 items-center justify-between gap-1 rounded-lg border p-2 @[260px]/panel:flex-col-reverse @[260px]/panel:items-start @[260px]/panel:justify-end @[320px]/panel:p-2.5">
              <dt className="text-[11px] leading-snug font-medium text-muted-foreground">{label}</dt>
              <dd className="max-w-full text-[clamp(14px,5cqi,22px)] leading-tight font-bold wrap-anywhere" title={exact ?? value}>
                {value}
              </dd>
            </div>
          ))}
        </dl>
        {note}
      </div>
      {children}
    </Card>
  );
}
