"use client"

import * as React from "react"
import { ChevronDownIcon, Settings2Icon } from "lucide-react"
import { useLocation, useNavigate } from "react-router"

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
  name: string
  logo: React.ReactNode
  url: string
  isActive: boolean
}

function matchesTeamRoute(pathname: string, url: string) {
  if (url === "/") return pathname === "/" || pathname.startsWith("/c/")
  return pathname === url || pathname.startsWith(`${url}/`)
}

export function TeamSwitcher({
  teams,
  onSettings,
}: {
  teams: Team[]
  onSettings: () => void
}) {
  const { t } = useTranslation()
  const location = useLocation()
  const navigate = useNavigate()
  const activeTeam =
    teams.find((team) => team.isActive) ??
    teams.find((team) => matchesTeamRoute(location.pathname, team.url)) ??
    teams[0]

  if (!activeTeam) {
    return null
  }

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
            <div className="flex size-6 shrink-0 items-center justify-center rounded-md [&_svg]:size-6 [&_img]:size-6">
              {activeTeam.logo}
            </div>
            <span className="min-w-0 flex-1 truncate text-left text-[15px] leading-5 font-[650]">
              {t(activeTeam.name)}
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
                  key={team.name}
                  onClick={() => navigate(team.url)}
                  className="gap-2 p-2"
                >
                  <div className="flex size-6 items-center justify-center rounded-md border">
                    {team.logo}
                  </div>
                  {t(team.name)}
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
