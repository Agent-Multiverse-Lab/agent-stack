import { useEffect, useState } from "react";
import { Navigate, Outlet, Route, Routes, useLocation } from "react-router";

import { ChatEntryProvider } from "@/context/ChatEntry";
import { useAuth } from "@/context/AuthContext";
import { useTranslation } from "@/i18n";
import AuthenticationPage, {
  resolveAuthRedirect,
} from "@/pages/auth/AuthenticationPage";
import MainLayout from "@/layouts/MainLayout/MainLayout";
import ChatPage from "@/pages/chat/ChatPage";
import DashboardPage from "@/pages/dashboard/DashboardPage";
import { HomePage } from "@/pages/home/HomePage";
import KnowledgePage from "@/pages/knowledge/KnowledgePage";
import KnowledgeBaseDetailPage from "@/pages/knowledge/KnowledgeBaseDetailPage";
import AgentPage from "@/pages/agent/AgentPage";
import SchedulesPage from "@/pages/schedules/SchedulesPage";
import SandboxPage from "@/pages/sandbox/SandboxPage";

function useRestoredSession() {
  const { accessToken, user, restore } = useAuth();
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let current = true;
    void restore().finally(() => {
      if (current) setReady(true);
    });
    return () => {
      current = false;
    };
  }, [restore]);

  return { accessToken, ready, user };
}

function RouteLoading() {
  const { t } = useTranslation();
  return (
    <div className="grid h-dvh place-items-center text-muted-foreground">
      {t("Loading...")}
    </div>
  );
}

function GuestRoute() {
  const { accessToken, ready } = useRestoredSession();
  const location = useLocation();

  if (!ready) return <RouteLoading />;
  return accessToken ? (
    <Navigate to={resolveAuthRedirect(location.state)} replace />
  ) : (
    <Outlet />
  );
}

function ProtectedRoute() {
  const { accessToken, ready, user } = useRestoredSession();
  const location = useLocation();

  if (!ready) return <RouteLoading />;
  return accessToken ? (
    <ChatEntryProvider key={user?.uid}>
      <Outlet />
    </ChatEntryProvider>
  ) : (
    <Navigate to="/login" state={{ from: location }} replace />
  );
}

export default function AppRoutes() {
  return (
    <Routes>
      <Route element={<GuestRoute />}>
        <Route path="login" element={<AuthenticationPage />} />
      </Route>
      <Route element={<ProtectedRoute />}>
        <Route path="home" element={<HomePage />} />
        <Route element={<MainLayout />}>
          <Route index element={<ChatPage />} />
          <Route path="c/:threadId" element={<ChatPage />} />
          <Route path="dashboard" element={<DashboardPage />} />
          <Route path="knowledge" element={<KnowledgePage />} />
          <Route path="knowledge/:kbId" element={<KnowledgeBaseDetailPage />} />
          <Route path="agent" element={<AgentPage />} />
          <Route path="schedules" element={<SchedulesPage />} />
          <Route path="sandbox" element={<SandboxPage />} />
        </Route>
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
