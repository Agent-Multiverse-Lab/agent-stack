"use client"

import type { ReactNode } from "react"
import logoUrl from "@/assets/logo.svg"
import { ChevronDownIcon, Settings2Icon } from "lucide-react"
import { useNavigate } from "react-router"

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar"
import { useTranslation } from "@/i18n"

type Team = {
  title: string
  icon: ReactNode
  url: string
  isActive: boolean
}

export function TeamSwitcher({
  teams,
  onSettings,
}: {
  teams: Team[]
  onSettings: () => void
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()

  return (
    <SidebarMenu>
      <SidebarMenuItem>
        <DropdownMenu>
          <DropdownMenuTrigger
            render={
              <SidebarMenuButton
                size="default"
                className="gap-2.5 px-1 data-open:bg-sidebar-accent data-open:text-sidebar-accent-foreground"
              />
            }
          >
            <img src={logoUrl} alt="" className="size-6 shrink-0 rounded-md" />
            <span className="min-w-0 flex-1 truncate text-left text-[15px] leading-5 font-[650] text-foreground">
              AM
            </span>
            <ChevronDownIcon className="ml-auto size-4" />
          </DropdownMenuTrigger>
          <DropdownMenuContent
            className="w-fit"
            align="start"
            side="right"
            sideOffset={4}
          >
            <DropdownMenuGroup>
              <DropdownMenuLabel className="text-xs text-muted-foreground">
                {t("Workspaces")}
              </DropdownMenuLabel>
              {teams.map((team) => (
                <DropdownMenuItem
                  key={team.title}
                  aria-current={team.isActive ? "page" : undefined}
                  onClick={() => navigate(team.url)}
                  className="gap-2 p-2"
                >
                  <div className="flex size-6 items-center justify-center rounded-md border">
                    {team.icon}
                  </div>
                  {t(team.title)}
                </DropdownMenuItem>
              ))}
            </DropdownMenuGroup>
            <DropdownMenuSeparator />
            <DropdownMenuGroup>
              <DropdownMenuItem
                className="gap-2 p-2"
                onClick={onSettings}
              >
                <div className="flex size-6 items-center justify-center rounded-md border bg-transparent">
                  <Settings2Icon className="size-4" />
                </div>
                <div className="font-medium text-muted-foreground">
                  {t("Settings")}
                </div>
              </DropdownMenuItem>
            </DropdownMenuGroup>
          </DropdownMenuContent>
        </DropdownMenu>
      </SidebarMenuItem>
    </SidebarMenu>
  )
}
