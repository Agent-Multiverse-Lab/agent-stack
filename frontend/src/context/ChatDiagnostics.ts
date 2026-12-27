import { createContext } from "react";

export const ChatDiagnostics = createContext<{ enabled: boolean; change: (enabled: boolean) => void }>({
  enabled: false,
  change: () => {},
});
