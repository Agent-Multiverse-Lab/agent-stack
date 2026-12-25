import { useState } from "react";
import { useNavigate, useParams } from "react-router";

import { CooperationSidebar } from "./components/CooperationSidebar";
import { CooperationToolProvider } from "./components/CooperationTool";
import { SessionWorkspace } from "./components/SessionWorkspace";
import { useSessionNavigation } from "./hooks/useSessionNavigation";

export default function ChatPage() {
  const { threadId } = useParams();
  const navigate = useNavigate();
  const [current, setCurrent] = useState({ id: "", active: false });
  const cooperation = useSessionNavigation(current.id === threadId ? current.id : "", current.active);

  return (
    <CooperationToolProvider sessions={cooperation.sessions} onOpen={cooperation.navigateToSession}>
      <section className="relative flex h-full min-h-0 min-w-0 flex-row bg-card text-foreground">
        <SessionWorkspace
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
