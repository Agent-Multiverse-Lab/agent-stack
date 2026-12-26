import { useLocation, useNavigate } from "react-router";

import { LoginForm } from "@/pages/auth/components/login-form";

type AuthRedirectState = {
  from?:
    | string
    | {
        pathname?: unknown;
        search?: unknown;
        hash?: unknown;
      };
};

export function resolveAuthRedirect(state: unknown): string {
  if (!state || typeof state !== "object" || !("from" in state)) return "/";
  const from = (state as AuthRedirectState).from;

  let pathname = "";
  let search = "";
  let hash = "";

  if (typeof from === "string") {
    if (!from.startsWith("/") || from.startsWith("//") || from.startsWith("/\\")) {
      return "/";
    }
    try {
      const parsed = new URL(from, "http://localhost");
      if (parsed.origin !== "http://localhost") return "/";
      pathname = parsed.pathname;
      search = parsed.search;
      hash = parsed.hash;
    } catch {
      return "/";
    }
  } else if (from && typeof from === "object") {
    if (typeof from.pathname !== "string") return "/";
    pathname = from.pathname;
    search =
      typeof from.search === "string" &&
      (from.search === "" || from.search.startsWith("?"))
        ? from.search
        : "";
    hash =
      typeof from.hash === "string" &&
      (from.hash === "" || from.hash.startsWith("#"))
        ? from.hash
        : "";
  } else {
    return "/";
  }

  if (
    !pathname.startsWith("/") ||
    pathname.startsWith("//") ||
    pathname.startsWith("/\\")
  ) {
    return "/";
  }
  if (pathname === "/login" || pathname.startsWith("/login/")) {
    return "/";
  }

  const target = `${pathname}${search}${hash}`;
  if (!target.startsWith("/") || target.startsWith("//")) {
    return "/";
  }
  return target;
}

export default function AuthenticationPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const target = resolveAuthRedirect(location.state);

  return (
    <main className="flex min-h-svh items-center justify-center bg-background p-6 text-foreground">
      <div className="w-full max-w-[900px]">
        <LoginForm
          onAuthenticated={() => navigate(target, { replace: true })}
        />
      </div>
    </main>
  );
}
