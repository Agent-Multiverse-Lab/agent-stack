import { type CSSProperties, useEffect, useState } from "react";
import { Outlet } from "react-router";
import { ChatDiagnostics } from "@/context/ChatDiagnostics";

import { AppSidebar } from "@/components/app-sidebar";
import { ProjectProvider } from "@/context/ProjectProvider";
import { useAuth } from "@/context/AuthContext";
import {
  SidebarInset,
  SidebarProvider,
} from "@/components/ui/sidebar";
import { useTranslation } from "@/i18n";
import { SearchChat } from "@/layouts/MainLayout/components/SearchChat";
import { Settings } from "@/layouts/MainLayout/components/Settings";

export default function MainLayout() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const [settings, setSettings] = useState<"general" | "account" | null>(null);
  const [debugUid, setDebugUid] = useState<string>();
  const [searchOpen, setSearchOpen] = useState(false);

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setSearchOpen((value) => !value);
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);

  return (
    <ProjectProvider key={user?.uid}>
      <ChatDiagnostics.Provider value={{
        enabled: !!user?.is_active && user.is_admin && debugUid === user.uid,
        change: (enabled) => setDebugUid(enabled ? user?.uid : undefined),
      }}>
      <SidebarProvider
        className="h-dvh min-h-0 overflow-hidden"
        style={{ "--sidebar-width": "230px" } as CSSProperties}
      >
        <AppSidebar
          variant="sidebar"
          aria-label={t("Application navigation")}
          onProfile={() => setSettings("account")}
          onSettings={() => setSettings("general")}
          onSearch={() => setSearchOpen(true)}
        />
        <SidebarInset className="min-h-0 min-w-0 overflow-hidden">
          <div className="min-h-0 flex-1 overflow-hidden">
            <Outlet />
          </div>
        </SidebarInset>
      </SidebarProvider>
      <Settings
        open={settings !== null}
        initialSection={settings ?? "general"}
        close={() => setSettings(null)}
        user={user}
      />
      <SearchChat open={searchOpen} close={() => setSearchOpen(false)} />
      </ChatDiagnostics.Provider>
    </ProjectProvider>
  );
}
