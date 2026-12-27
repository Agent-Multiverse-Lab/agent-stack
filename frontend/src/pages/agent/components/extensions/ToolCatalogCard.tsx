import {
  BookOpen, Bot, Calculator, ChevronRight, CircleHelp, CirclePlus, Clock, FileCheck,
  FileText, FolderOutput, Globe, ImageIcon, ImagePlus, Network, Send, Square, Wrench, type LucideIcon,
} from "lucide-react"

import type { ToolCatalogItem } from "@/api/tool"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { useTranslation } from "@/i18n"

const toolIcons = new Map<string, LucideIcon>([
  ["ask_user", CircleHelp],
  ["calculator", Calculator],
  ["knowledge_search", BookOpen],
  ["web_search", Globe],
  ["present_artifacts", FolderOutput],
  ["generate_image", ImagePlus],
  ["edit_image", ImageIcon],
  ["list_agents", Bot],
  ["list_sessions", Network],
  ["create_session", CirclePlus],
  ["spawn_agent", CirclePlus],
  ["send_message", Send],
  ["submit_input", Send],
  ["send_task", Send],
  ["get_result", FileCheck],
  ["get_turn", FileCheck],
  ["wait_sessions", Clock],
  ["wait_inputs", Clock],
  ["wait_for_turns", Clock],
  ["cancel_turn", Square],
])

export function ToolCatalogCard({ tool, categoryLabel }: { tool: ToolCatalogItem, categoryLabel: string }) {
  const { t } = useTranslation()
  const Icon = toolIcons.get(tool.slug) ?? Wrench
  const description = tool.description || t("No description")
  const tags = [...new Set(tool.tags)]
  const icon = (
    <span className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-selection text-selection-foreground">
      <Icon className="size-5" aria-hidden />
    </span>
  )

  return (
    <article aria-label={tool.name} className="h-full">
      <Dialog>
        <Card className="relative h-full p-4 hover:border-input hover:bg-muted">
          <div className="flex items-center gap-2.5">
            {icon}
            <div className="min-w-0 flex-1">
              <h3 className="truncate text-sm font-semibold">{tool.name}</h3>
              <p className="truncate font-mono text-xs text-muted-foreground">{tool.slug}</p>
            </div>
            <ChevronRight className="size-4 shrink-0 text-muted-foreground group-hover/card:text-primary" aria-hidden />
          </div>
          <p className="line-clamp-2 min-h-10 text-[13px] leading-5 wrap-anywhere text-muted-foreground">
            {description}
          </p>
          <div className="mt-auto flex flex-wrap items-center gap-1.5">
            <Badge variant="secondary" className="max-w-full">{categoryLabel}</Badge>
            {tags.filter((tag) => tag !== categoryLabel).slice(0, 2).map((tag) => (
              <Badge key={tag} variant="outline" className="max-w-full">{tag}</Badge>
            ))}
          </div>
          <DialogTrigger render={
            <Button variant="ghost" aria-label={t("View {{name}} details", { name: tool.name })}
              className="absolute inset-0 h-full w-full cursor-pointer border-0 p-0 hover:bg-transparent focus-visible:ring-inset aria-expanded:bg-transparent" />
          } />
        </Card>

        <DialogContent className="flex max-h-[calc(100dvh-32px)] w-[calc(100vw-24px)] max-w-[640px] flex-col gap-0 overflow-hidden p-0">
          <DialogHeader className="flex-row items-center gap-3 border-b p-4 pr-14 sm:px-6 sm:pr-14">
            {icon}
            <div className="min-w-0 wrap-anywhere">
              <DialogTitle className="text-lg">{tool.name}</DialogTitle>
              <p className="font-mono text-xs text-muted-foreground">{tool.slug}</p>
            </div>
          </DialogHeader>
          <div className="min-h-0 space-y-5 overflow-y-auto p-4 wrap-anywhere sm:p-6">
            <DialogDescription className="whitespace-pre-wrap">{description}</DialogDescription>
            {tool.config_guide && (
              <section className="space-y-1 rounded-lg bg-muted p-3">
                <h3 className="flex items-center gap-2 font-medium">
                  <FileText className="size-4 text-primary" aria-hidden />
                  {t("Configuration guide")}
                </h3>
                <p className="whitespace-pre-wrap">{tool.config_guide}</p>
              </section>
            )}
            <dl className="flex flex-wrap gap-x-8 gap-y-3 text-xs">
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                <dt className="text-muted-foreground">{t("Category")}</dt>
                <dd className="min-w-0">
                  <Badge variant="secondary" className="h-auto min-h-5.5 max-w-full whitespace-normal">{categoryLabel}</Badge>
                </dd>
              </div>
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                <dt className="text-muted-foreground">{t("Tags")}</dt>
                <dd className="flex min-w-0 flex-wrap gap-1.5">
                  {tags.length ? tags.map((tag) => (
                    <Badge key={tag} variant="outline" className="h-auto min-h-5.5 max-w-full whitespace-normal">{tag}</Badge>
                  )) : t("None")}
                </dd>
              </div>
            </dl>
            <ToolParameters args={tool.args} />
          </div>
        </DialogContent>
      </Dialog>
    </article>
  )
}

function ToolParameters({ args }: { args: ToolCatalogItem["args"] }) {
  const { t } = useTranslation()
  return (
    <section className="space-y-2">
      <h3 className="font-medium">{t("Parameters")}</h3>
      {args.length ? (
        <Table aria-label={t("Parameters")} className="table-fixed text-xs">
          <TableHeader>
            <TableRow className="max-sm:grid max-sm:grid-cols-2">
              <TableHead scope="col" className="h-8 px-2 max-sm:py-1.5 sm:w-[28%]">{t("Parameter name")}</TableHead>
              <TableHead scope="col" className="h-8 px-2 max-sm:py-1.5 sm:w-[22%]">{t("Type")}</TableHead>
              <TableHead scope="col" className="h-8 px-2 max-sm:sr-only">{t("Description")}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {args.map((arg) => (
              <TableRow key={arg.name} className="max-sm:grid max-sm:grid-cols-2">
                <TableCell className="p-2 align-top">
                  <code className="block font-medium">{arg.name}</code>
                  <span className={arg.required ? "text-primary" : "text-muted-foreground"}>
                    {t(arg.required ? "Required" : "Optional")}
                  </span>
                </TableCell>
                <TableCell className="p-2 align-top font-mono">{arg.type || t("Type unspecified")}</TableCell>
                <TableCell className="p-2 align-top whitespace-pre-line text-muted-foreground max-sm:col-span-2 max-sm:pt-0">
                  {arg.description || "—"}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      ) : <p className="text-sm text-muted-foreground">{t("No declared parameters")}</p>}
    </section>
  )
}
