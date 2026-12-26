import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { getCurrentUser } from "@/api/auth";
import { ApiError, FetchApiClient } from "@/api/client";
import { getAccessToken, saveAccessToken } from "@/api/session";
import { AuthProvider, useAuth } from "@/context/AuthContext";

vi.mock("@/api/auth", () => ({
  getCurrentUser: vi.fn(),
  loginUser: vi.fn(),
  registerUser: vi.fn(),
}));

const wrapper = ({ children }: { children: ReactNode }) => (
  <AuthProvider>{children}</AuthProvider>
);

describe("AuthContext", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    cleanup();
    localStorage.clear();
    vi.clearAllMocks();
    vi.unstubAllGlobals();
  });

  it("keeps stored token when restore encounters network or 5xx error", async () => {
    saveAccessToken("valid-token");
    vi.mocked(getCurrentUser).mockRejectedValueOnce(new TypeError("Failed to fetch"));

    const { result } = renderHook(() => useAuth(), { wrapper });

    let restored = true;
    await act(async () => {
      restored = await result.current.restore();
    });

    expect(restored).toBe(false);
    expect(result.current.accessToken).toBe("valid-token");
    expect(getAccessToken()).toBe("valid-token");

    vi.mocked(getCurrentUser).mockRejectedValueOnce(new ApiError("Server error", 503));
    await act(async () => {
      restored = await result.current.restore();
    });

    expect(restored).toBe(false);
    expect(result.current.accessToken).toBe("valid-token");
    expect(getAccessToken()).toBe("valid-token");
  });

  it("clears stored token when restore receives 401 or 403", async () => {
    saveAccessToken("revoked-token");
    vi.mocked(getCurrentUser).mockRejectedValueOnce(new ApiError("Unauthorized", 401));

    const { result } = renderHook(() => useAuth(), { wrapper });

    await act(async () => {
      await result.current.restore();
    });

    expect(result.current.accessToken).toBeNull();
    expect(getAccessToken()).toBeNull();

    saveAccessToken("forbidden-token");
    vi.mocked(getCurrentUser).mockRejectedValueOnce(new ApiError("Forbidden", 403));

    const second = renderHook(() => useAuth(), { wrapper });
    await act(async () => {
      await second.result.current.restore();
    });

    expect(second.result.current.accessToken).toBeNull();
    expect(getAccessToken()).toBeNull();
  });

  it("logs out when an authenticated API request receives 401", async () => {
    saveAccessToken("active-token");
    const client = new FetchApiClient();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ detail: "Session expired" }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );

    const { result } = renderHook(() => useAuth(), { wrapper });
    expect(result.current.accessToken).toBe("active-token");

    await act(async () => {
      await expect(
        client.apiGet("/api/v1/agents/sessions", { requiresAuth: true }),
      ).rejects.toMatchObject({ status: 401 });
    });

    expect(result.current.accessToken).toBeNull();
    expect(getAccessToken()).toBeNull();
  });
});
