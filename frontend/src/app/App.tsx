import { useEffect } from "react";
import { useLocation } from "react-router";

import AppRoutes from "@/app/routes";
import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { useTranslation } from "@/i18n";

export default function App() {
  const { t } = useTranslation();
  const location = useLocation();
  useEffect(() => {
    const titles: Record<string, string> = {
      "/": "Chat",
      "/home": "Home",
      "/login": "Log in",
      "/knowledge": "Knowledge",
      "/agent": "Agent",
      "/dashboard": "Dashboard",
      "/schedules": "Schedules",
      "/sandbox": "Sandbox",
    };
    const page =
      titles[location.pathname] ??
      (location.pathname.startsWith("/c/")
        ? "Chat"
        : location.pathname.startsWith("/knowledge/")
          ? "Knowledge"
          : "AM");
    document.title = page === "AM" ? "AM" : `${t(page)} · AM`;
  }, [location.pathname, t]);
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [location.pathname]);
  return (
    <TooltipProvider>
      <AppRoutes />
      <Toaster position="top-center" richColors />
    </TooltipProvider>
  );
}
