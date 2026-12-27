import { createContext, useContext, useEffect, useRef, type ReactNode, type RefObject } from "react";
import { useLocation } from "react-router";

type Entry = { text: string; agentId?: string };
const ChatEntry = createContext<RefObject<Entry | null> | null>(null);

export function ChatEntryProvider({ children }: { children: ReactNode }) {
  const pending = useRef<Entry | null>(null);
  const location = useLocation();
  useEffect(() => {
    if (location.pathname !== "/") pending.current = null;
  }, [location]);
  return <ChatEntry.Provider value={pending}>{children}</ChatEntry.Provider>;
}

export function useChatEntry() {
  return useContext(ChatEntry);
}

/** 等新会话的路由重置完成，再把一次性草稿交给仍挂载的主编辑器。 */
export function useReceiveChatEntry(
  isNewChat: boolean,
  draft: string,
  setDraft: (text: string) => void,
  selectAgent?: (id: string) => void,
) {
  const pending = useChatEntry();
  useEffect(() => {
    if (!isNewChat || !pending?.current) return;
    let active = true;
    queueMicrotask(() => {
      if (!active || !pending.current) return;
      const entry = pending.current;
      pending.current = null;
      if (draft) return;
      if (entry.agentId) selectAgent?.(entry.agentId);
      setDraft(entry.text);
    });
    return () => { active = false; };
  }, [isNewChat, draft, pending, setDraft, selectAgent]);
}
