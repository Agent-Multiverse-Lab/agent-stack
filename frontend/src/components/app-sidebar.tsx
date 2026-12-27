"use client";

import * as React from "react";
import {
  BoxIcon,
  ChartColumnIcon,
  CalendarClockIcon,
  HardDriveIcon,
  HouseIcon,
  LibraryBigIcon,
  MessageCircleIcon,
  MessageCirclePlusIcon,
  PanelLeftOpenIcon,
  SearchIcon,
} from "lucide-react";
import { useLocation, useNavigate } from "react-router";

import logoUrl from "@/assets/logo.svg";
import { BackgroundJobsDrawer } from "@/components/common/job-center/BackgroundJobsDrawer";
import { NavMain } from "@/components/nav-main";
import { NavProjects } from "@/components/nav-projects";
import { NavSessionPanel } from "@/components/nav-session-panel";
import { NavPinned } from "@/components/nav-pinned";
import { NavProjectList } from "@/components/nav-project-list";
import { useProjects } from "@/context/projects";
import { NavUser } from "@/components/nav-user";
import { TeamSwitcher } from "@/components/team-switcher";
import { Button } from "@/components/ui/button";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarHeader,
  SidebarRail,
  useSidebar,
  SidebarTrigger,
} from "@/components/ui/sidebar";
import { useAccountName } from "@/context/useAccountName";
import { useAuth } from "@/context/AuthContext";
import { useTranslation } from "@/i18n";

type AppSidebarProps = React.ComponentProps<typeof Sidebar> & {
  onProfile: () => void;
  onSettings: () => void;
  onSearch: () => void;
};

export function AppSidebar({
  onProfile,
  onSettings,
  onSearch,
  ...props
}: AppSidebarProps) {
  const { accessToken, user, logout } = useAuth();
  const { name } = useAccountName(user);
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();
  const { projects, revision, refresh, expand, newChatUrl } = useProjects();

  const { open, compact, setOpen } = useSidebar();
  const isChat = location.pathname === "/" || location.pathname.startsWith("/c/");
  const [rail, setRail] = React.useState<HTMLDivElement | null>(null);
  const showPanel = !compact && !open && isChat && !!accessToken;
  const [lastChat, setLastChat] = React.useState("/");
  React.useEffect(() => {
    if (isChat) setLastChat(location.pathname + location.search);
  }, [isChat, location.pathname, location.search]);
  const closeCompact = React.useEffectEvent(() => {
    if (compact) setOpen(false);
  });
  React.useEffect(() => { closeCompact(); }, [location.key]);

  const chat = { title: "Chat", url: lastChat, icon: <MessageCircleIcon />, isActive: isChat };
  const newChat = { title: "New chat", url: newChatUrl, icon: <MessageCirclePlusIcon />, isActive: location.pathname === "/" };
  const sections = [
    { title: "Home", url: "/home", icon: <HouseIcon />, isActive: location.pathname === "/home" },
    { title: "Agent", url: "/agent", icon: <BoxIcon />, isActive: location.pathname.startsWith("/agent") },
    { title: "Schedules", url: "/schedules", icon: <CalendarClockIcon />, isActive: location.pathname === "/schedules" },
    { title: "Sandbox", url: "/sandbox", icon: <HardDriveIcon />, isActive: location.pathname.startsWith("/sandbox") },
    { title: "Knowledge", url: "/knowledge", icon: <LibraryBigIcon />, isActive: location.pathname.startsWith("/knowledge") },
    ...(user?.is_admin ? [{ title: "Dashboard", url: "/dashboard", icon: <ChartColumnIcon />, isActive: location.pathname === "/dashboard" }] : []),
  ];

  const sessionList = accessToken && <>
    <NavPinned projects={projects} revision={revision} onChanged={refresh} onOpenProject={(id) => {
      expand(id);
      const target = document.getElementById(`project-${id}`);
      target?.scrollIntoView({ block: "nearest" });
      target?.focus();
    }} />
    <NavProjectList />
    <NavProjects revision={revision} onChanged={refresh} />
  </>;

  return <>
    <Sidebar collapsible="icon" {...props} onKeyDown={(event) => {
      if (compact && event.key === "Escape" && !event.defaultPrevented) setOpen(false);
    }}>
      {compact && open && (
        <Button
          variant="ghost"
          aria-label={t("Toggle Sidebar")}
          tabIndex={-1}
          className="fixed inset-y-0 right-0 left-(--sidebar-width) h-dvh rounded-none border-0 bg-overlay/40 hover:bg-overlay/40"
          onClick={() => setOpen(false)}
        />
      )}
      <SidebarHeader className="mt-1.5 h-8 flex-row items-center gap-0.5 px-2 py-0">
        <div className="min-w-0 flex-1 group-data-[collapsible=icon]:hidden">
          <TeamSwitcher teams={[chat, ...sections]} onSettings={onSettings} />
        </div>
        {accessToken && (
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={t("Search sessions")}
            title={t("Search sessions")}
            className="size-[30px] shrink-0 rounded-[7px] text-muted-foreground hover:text-foreground group-data-[collapsible=icon]:hidden"
            onClick={onSearch}
          >
            <SearchIcon className="size-4" />
          </Button>
        )}
        <SidebarTrigger
          aria-expanded={open}
          className="group/expand size-[30px] shrink-0 rounded-[7px] text-muted-foreground aria-expanded:bg-transparent aria-expanded:text-muted-foreground group-data-[collapsible=icon]:mx-auto"
        >
          {!open ? (
            <>
              <img src={logoUrl} alt="" className="size-6 group-hover/expand:hidden group-focus-visible/expand:hidden" />
              <PanelLeftOpenIcon className="hidden size-5 group-hover/expand:block group-focus-visible/expand:block" />
            </>
          ) : null}
        </SidebarTrigger>
      </SidebarHeader>
      <NavMain items={[newChat, ...sections]} />
      <SidebarContent className="mt-4 gap-4 scroll-pb-10 overscroll-contain pb-10">
        {showPanel ? <div ref={setRail} /> : sessionList}
      </SidebarContent>
      <SidebarFooter className="relative px-2 pt-0 pb-1.5 before:pointer-events-none before:absolute before:inset-x-0 before:bottom-full before:h-10 before:bg-linear-to-t before:from-sidebar before:to-transparent">
        {accessToken && user?.is_active && <BackgroundJobsDrawer key={user.uid} />}
        <NavUser
          user={{ name: name || t("AM User"), email: user?.email ?? "", avatar: "" }}
          onProfile={onProfile}
          onSettings={onSettings}
          onLogout={() => {
            // Keep the route guard from saving the old page as a login redirect.
            React.startTransition(() => {
              logout();
              navigate("/login", { replace: true, state: null });
            });
          }}
        />
      </SidebarFooter>
      <SidebarRail />
    </Sidebar>
    {showPanel && (
      <NavSessionPanel rail={rail} onSearch={onSearch} newChatUrl={newChatUrl}>
        {sessionList}
      </NavSessionPanel>
    )}
  </>;
}
