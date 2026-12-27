import { useSyncExternalStore } from "react";

import type { UserResponse } from "@/api/auth";

const changeEvent = "am-account-name";

function subscribe(refresh: () => void) {
  window.addEventListener("storage", refresh);
  window.addEventListener(changeEvent, refresh);
  return () => {
    window.removeEventListener("storage", refresh);
    window.removeEventListener(changeEvent, refresh);
  };
}

/** A browser preference only. The server identity and sign-in address stay unchanged. */
export function useAccountName(user: UserResponse | null) {
  const key = user && `am.display-name.${user.uid}`;
  const alias = useSyncExternalStore(subscribe, () => key && localStorage.getItem(key));
  const fallback = user?.email.split("@")[0] ?? "";
  const save = (name: string) => {
    if (!key) return;
    if (name && name !== fallback) localStorage.setItem(key, name);
    else localStorage.removeItem(key);
    window.dispatchEvent(new Event(changeEvent));
  };
  return { name: alias || fallback, save };
}
