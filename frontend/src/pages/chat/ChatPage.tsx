import { useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router";

import { CooperationSidebar } from "./components/CooperationSidebar";
import { CooperationToolProvider } from "./components/CooperationTool";
import { SessionWorkspace } from "./components/SessionWorkspace";
import { useSessionNavigation } from "./hooks/useSessionNavigation";

export default function ChatPage() {
  const { threadId } = useParams();
  const navigate = useNavigate();
  const [search, setSearch] = useSearchParams();
  const projectId = threadId ? undefined : search.get("project") || undefined;
  const [current, setCurrent] = useState({ id: "", active: false });
  const cooperation = useSessionNavigation(current.id === threadId ? current.id : "", current.active);

  return (
    <CooperationToolProvider sessions={cooperation.sessions} onOpen={cooperation.navigateToSession}>
      <section className="@container/workspace relative flex h-full min-h-0 min-w-0 flex-row bg-card text-foreground">
        <SessionWorkspace
          projectId={projectId}
          requestedAgentId={threadId ? undefined : search.get("agent_id") || undefined}
          onSelectAgent={(id) => {
            const next = new URLSearchParams(search);
            next.set("agent_id", id);
            void setSearch(next, { replace: true });
          }}
          threadId={threadId}
          tree={cooperation}
          onStatus={setCurrent}
          onCreated={(id) => void navigate(`/c/${encodeURIComponent(id)}`, { replace: true })}
        />
        <CooperationSidebar key={cooperation.currentId} tree={cooperation} />
      </section>
    </CooperationToolProvider>
  );
}
