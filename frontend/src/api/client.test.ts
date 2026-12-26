import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { ApiError, FetchApiClient, onUnauthorized } from "@/api/client"
import { clearAccessToken, saveAccessToken } from "@/api/session"

describe("FetchApiClient", () => {
  const client = new FetchApiClient()

  beforeEach(() => {
    clearAccessToken()
  })

  afterEach(() => {
    clearAccessToken()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it("throws ApiError(401) when requiresAuth is true and token is missing", async () => {
    const listener = vi.fn()
    const unsubscribe = onUnauthorized(listener)
    try {
      await expect(
        client.apiFetch("/api/auth/me", { requiresAuth: true })
      ).rejects.toMatchObject({
        name: "ApiError",
        status: 401,
      })
      expect(listener).not.toHaveBeenCalled()
    } finally {
      unsubscribe()
    }
  })

  it("extracts readable message from FastAPI 422 detail array", async () => {
    saveAccessToken("token-1")
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            detail: [
              {
                loc: ["body", "email"],
                msg: "value is not a valid email address",
              },
            ],
          }),
          { status: 422, headers: { "Content-Type": "application/json" } }
        )
      )
    )

    let caught: unknown
    try {
      await client.apiPost("/api/auth/register", { email: "bad" }, { requiresAuth: false })
    } catch (error) {
      caught = error
    }
    expect(caught).toBeInstanceOf(ApiError)
    expect(caught).toMatchObject({
      status: 422,
      message: "email: value is not a valid email address",
    })
  })

  it("notifies unauthorized listeners on 401 for authenticated requests only", async () => {
    saveAccessToken("expired-token")
    const listener = vi.fn()
    const unsubscribe = onUnauthorized(listener)

    try {
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue(
          new Response(JSON.stringify({ detail: "Invalid credentials" }), {
            status: 401,
            headers: { "Content-Type": "application/json" },
          })
        )
      )

      await expect(
        client.apiPost("/api/auth/login", {}, { requiresAuth: false })
      ).rejects.toMatchObject({ status: 401, message: "Invalid credentials" })
      expect(listener).not.toHaveBeenCalled()

      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue(
          new Response(JSON.stringify({ detail: "Token expired" }), {
            status: 401,
            headers: { "Content-Type": "application/json" },
          })
        )
      )

      await expect(
        client.apiGet("/api/auth/me", { requiresAuth: true })
      ).rejects.toMatchObject({ status: 401, message: "Token expired" })
      expect(listener).toHaveBeenCalledTimes(1)
    } finally {
      unsubscribe()
    }
  })
})
