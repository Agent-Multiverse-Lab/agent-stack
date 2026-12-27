import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { ReactNode } from "react";

import { changePassword, getCurrentUser, loginUser, registerUser } from "@/api/auth";
import type { ChangePasswordRequest, LoginRequest, RegisterRequest, UserResponse } from "@/api/auth";
import { ApiError, onUnauthorized } from "@/api/client";
import {
  clearAccessToken,
  getAccessToken,
  saveAccessToken,
} from "@/api/session";

interface AuthState {
  accessToken: string | null;
  user: UserResponse | null;
  login: (payload: LoginRequest) => Promise<void>;
  register: (payload: RegisterRequest) => Promise<UserResponse>;
  logout: () => void;
  restore: (refresh?: boolean) => Promise<boolean>;
  updatePassword: (payload: ChangePasswordRequest) => Promise<boolean>;
}

const AuthContext = createContext<AuthState | null>(null);

const isExpired = (token: string) => {
  try {
    const payload = JSON.parse(
      atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")),
    ) as { exp?: unknown };
    return typeof payload.exp === "number" && payload.exp * 1000 <= Date.now();
  } catch {
    return false;
  }
};

export function AuthProvider({ children }: { children: ReactNode }) {
  const [accessToken, setAccessToken] = useState<string | null>(getAccessToken);
  const [user, setUser] = useState<UserResponse | null>(null);
  const tokenRef = useRef(accessToken);
  const userRef = useRef(user);
  const validatedToken = useRef<string | null>(null);
  const restorePromise = useRef<Promise<boolean> | null>(null);

  const logout = useCallback(() => {
    tokenRef.current = null;
    userRef.current = null;
    validatedToken.current = null;
    setAccessToken(null);
    setUser(null);
    clearAccessToken();
  }, []);

  useEffect(() => onUnauthorized(logout), [logout]);

  const restore = useCallback(async (refresh = false) => {
    const token = tokenRef.current;
    if (!token || getAccessToken() !== token) return false;
    if (isExpired(token)) {
      logout();
      return false;
    }
    if (!refresh && validatedToken.current === token && userRef.current) return true;
    if (restorePromise.current) return restorePromise.current;

    const request = (async () => {
      try {
        const currentUser = await getCurrentUser();
        if (tokenRef.current !== token || getAccessToken() !== token) return false;
        if (userRef.current && currentUser.uid !== userRef.current.uid) return false;
        userRef.current = currentUser;
        setUser(currentUser);
        validatedToken.current = token;
        return true;
      } catch (error) {
        if (
          tokenRef.current === token &&
          getAccessToken() === token &&
          error instanceof ApiError &&
          (error.status === 401 || error.status === 403)
        ) {
          logout();
        }
        return false;
      }
    })();
    restorePromise.current = request;
    try {
      return await request;
    } finally {
      if (restorePromise.current === request) restorePromise.current = null;
    }
  }, [logout]);

  const updatePassword = useCallback(async (payload: ChangePasswordRequest) => {
    // A different tab may have signed in since the form opened.
    if (!accessToken || accessToken !== tokenRef.current) return false;
    await changePassword(payload, accessToken);
    if (accessToken !== tokenRef.current || accessToken !== getAccessToken()) return false;
    logout();
    return true;
  }, [accessToken, logout]);

  const login = useCallback(async (payload: LoginRequest) => {
    const response = await loginUser(payload);
    tokenRef.current = response.access_token;
    userRef.current = response.user;
    validatedToken.current = response.access_token;
    saveAccessToken(response.access_token);
    setAccessToken(response.access_token);
    setUser(response.user);
  }, []);

  const value = useMemo(
    () => ({
      accessToken,
      user,
      login,
      register: registerUser,
      logout,
      restore,
      updatePassword,
    }),
    [accessToken, user, login, logout, restore, updatePassword],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) throw new Error("AuthProvider is missing");
  return context;
}
