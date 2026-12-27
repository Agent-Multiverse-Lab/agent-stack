import type { ComponentProps } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter, useLocation } from "react-router"

import App from "@/app/App"
import { AuthProvider } from "@/context/AuthContext"
import { ModelProvider } from "@/context/ModelContext"
import { getCurrentUser, loginUser, registerUser } from "@/api/auth"
import { listModels } from "@/api/model"
import { resolveAuthRedirect } from "@/pages/auth/AuthenticationPage"
import { installBrowserStubs } from "@/test/browserStubs"

vi.mock("@/api/auth", () => ({
  getAccountActivity: vi.fn().mockResolvedValue({ daily_message_counts: [] }),
  getCurrentUser: vi.fn(),
  loginUser: vi.fn(),
  registerUser: vi.fn()
}))
vi.mock("@/api/model", () => ({
  listModels: vi.fn()
}))

const user = {
  id: 1,
  uid: "test-user",
  email: "test@example.com",
  is_active: true,
  is_admin: false
}

function LocationProbe() {
  const location = useLocation()
  return (
    <output data-testid="location">
      {`${location.pathname}${location.search}${location.hash}`}
    </output>
  )
}

type InitialEntry = NonNullable<ComponentProps<typeof MemoryRouter>["initialEntries"]>[number]

function renderRoute(entry: InitialEntry) {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <LocationProbe />
      <AuthProvider>
        <ModelProvider>
          <App />
        </ModelProvider>
      </AuthProvider>
    </MemoryRouter>
  )
}

describe("authentication routes", () => {
  beforeEach(() => {
    localStorage.clear()
    document.cookie = "sidebar_state=; path=/; max-age=0"
    vi.mocked(getCurrentUser).mockResolvedValue(user)
    vi.mocked(listModels).mockResolvedValue({})
    installBrowserStubs()
  })
  afterEach(() => {
    cleanup()
    document.cookie = "sidebar_state=; path=/; max-age=0"
    vi.clearAllMocks()
    vi.unstubAllGlobals()
  })

  it("redirects a guest from a protected page to login", async () => {
    renderRoute("/agent")
    expect(await screen.findByRole("heading", { name: "Welcome back" })).toBeTruthy()
    expect(getCurrentUser).not.toHaveBeenCalled()
  })

  it("restores a session before rendering a protected page", async () => {
    localStorage.setItem("au.access_token", "test-token")
    renderRoute("/agent")
    expect(await screen.findByRole("heading", { name: "Agent management", level: 1 })).toBeTruthy()
    expect(getCurrentUser).toHaveBeenCalledOnce()
  })

  it("disables the collapsed confirmation container when returning to login", async () => {
    renderRoute("/login")
    const createAccount = await screen.findByRole("button", { name: "Create one" })
    const confirmation = screen.getByLabelText("Ensure your password") as HTMLInputElement
    expect(confirmation.disabled).toBe(true)
    expect(confirmation.required).toBe(false)

    fireEvent.click(createAccount)
    expect(confirmation.disabled).toBe(false)
    expect(confirmation.required).toBe(true)
    fireEvent.change(confirmation, { target: { value: "password123" } })

    fireEvent.click(screen.getByRole("button", { name: "Log in" }))
    expect(confirmation.disabled).toBe(true)
    expect(confirmation.required).toBe(false)
    expect(confirmation.value).toBe("")
    expect(confirmation.closest("[inert]")?.getAttribute("aria-hidden")).toBe("true")

    fireEvent.click(screen.getByRole("button", { name: "Create one" }))
    expect(confirmation.disabled).toBe(false)
    expect(confirmation.closest("[inert]")).toBeNull()
  })

  it("validates registration passwords before calling the API", async () => {
    renderRoute("/login")
    fireEvent.click(await screen.findByRole("button", { name: "Create one" }))
    fireEvent.change(screen.getByRole("textbox", { name: "Email" }), {
      target: { value: "test@example.com" }
    })
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "password123" }
    })
    fireEvent.change(screen.getByLabelText("Ensure your password"), {
      target: { value: "different123" }
    })
    fireEvent.click(screen.getByRole("button", { name: "Create Account" }))
    expect((await screen.findByRole("alert")).textContent).toContain("Passwords do not match")
    expect(registerUser).not.toHaveBeenCalled()
  })

  it("signs in with the shadcn login form", async () => {
    vi.mocked(loginUser).mockResolvedValue({
      access_token: "test-token",
      token_type: "bearer",
      user
    })
    renderRoute("/login")
    fireEvent.change(await screen.findByRole("textbox", { name: "Email" }), {
      target: { value: " Test@Example.com " }
    })
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "password123" }
    })
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }))

    await waitFor(() => expect(loginUser).toHaveBeenCalledWith({
      email: "test@example.com",
      password: "password123"
    }))
    expect(localStorage.getItem("au.access_token")).toBe("test-token")
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Welcome back" })).toBeNull())
  })

  it("registers an account and returns to sign in", async () => {
    vi.mocked(registerUser).mockResolvedValue(user)
    renderRoute("/login")
    fireEvent.click(await screen.findByRole("button", { name: "Create one" }))
    fireEvent.change(screen.getByRole("textbox", { name: "Email" }), {
      target: { value: "Test@Example.com" }
    })
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "password123" }
    })
    fireEvent.change(screen.getByLabelText("Ensure your password"), {
      target: { value: "password123" }
    })
    fireEvent.click(screen.getByRole("button", { name: "Create Account" }))

    await waitFor(() => expect(registerUser).toHaveBeenCalledWith({
      email: "test@example.com",
      password: "password123"
    }))
    expect((await screen.findByRole("alert")).textContent).toContain("Account created successfully")
    expect(screen.getByRole("button", { name: "Sign In" })).toBeTruthy()
  })

  it("uses the shadcn sidebar for navigation and account actions", async () => {
    localStorage.setItem("au.access_token", "test-token")
    const { container } = renderRoute("/agent")
    expect(await screen.findByRole("heading", { name: "Agent management", level: 1 })).toBeTruthy()
    const navigation = screen.getByRole("navigation", {
      name: "Primary navigation",
    })
    expect(navigation).toBeTruthy()
    expect(within(navigation).getByRole("link", { name: "Agent" }).getAttribute("href")).toBe("/agent")
    expect(within(navigation).queryByRole("link", { name: "Library" })).toBeNull()
    const newChat = within(navigation).getByRole("link", { name: "New chat" })
    expect(within(navigation).getAllByRole("link")[0]).toBe(newChat)
    expect(newChat.getAttribute("href")).toBe("/")
    expect(within(navigation).queryByRole("link", { name: "Chat" })).toBeNull()

    const sidebar = container.querySelector('[data-slot="sidebar"][data-state]')
    expect(sidebar?.getAttribute("data-state")).toBe("expanded")
    const sidebarTrigger = container.querySelector(
      '[data-sidebar="trigger"]',
    ) as HTMLButtonElement
    fireEvent.click(sidebarTrigger)
    expect(sidebar?.getAttribute("data-state")).toBe("collapsed")
    expect(within(navigation).getAllByRole("link")[0]).toBe(newChat)
    fireEvent.click(sidebarTrigger)
    expect(sidebar?.getAttribute("data-state")).toBe("expanded")

    fireEvent.click(screen.getByRole("button", { name: "Open AM User account menu" }))
    fireEvent.click(await screen.findByRole("menuitem", { name: "Settings" }))
    expect(screen.getByRole("dialog", { name: "Settings" })).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Account" }))
    expect(
      within(screen.getByRole("dialog", { name: "Settings" })).getByText(
        "test@example.com",
      ),
    ).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "General" }))
    fireEvent.click(screen.getByRole("combobox", { name: "Theme" }))
    expect(screen.getByRole("option", { name: "Dark" })).toBeTruthy()
  })

  it("shows the shared sidebar on the knowledge route", async () => {
    localStorage.setItem("au.access_token", "test-token")
    renderRoute("/knowledge")
    expect(await screen.findByRole("region", { name: "Knowledge Bases" })).toBeTruthy()
    expect(screen.getAllByRole("navigation", { name: "Primary navigation" })).toHaveLength(1)
  })

  it("opens the account settings directly from Profile", async () => {
    localStorage.setItem("au.access_token", "test-token")
    renderRoute("/agent")
    fireEvent.click(await screen.findByRole("button", { name: "Open AM User account menu" }))
    fireEvent.click(await screen.findByRole("menuitem", { name: "Profile" }))
    const account = await screen.findByRole("region", { name: "Account" })
    expect(within(account).getByText(user.uid)).toBeTruthy()
    expect(within(account).getByRole("button", { name: "Change password" })).toBeTruthy()
  })

  it("restores the deep-link target including search and hash after login", async () => {
    vi.mocked(loginUser).mockResolvedValue({
      access_token: "test-token",
      token_type: "bearer",
      user
    })
    renderRoute("/agent?tab=tools#overview")
    expect(await screen.findByRole("heading", { name: "Welcome back" })).toBeTruthy()
    expect(screen.getByTestId("location").textContent).toBe("/login")

    fireEvent.change(screen.getByRole("textbox", { name: "Email" }), {
      target: { value: "test@example.com" }
    })
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "password123" }
    })
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }))

    expect(await screen.findByRole("heading", { name: "Agent management", level: 1 })).toBeTruthy()
    expect(screen.getByTestId("location").textContent).toBe("/agent?tab=tools#overview")
  })

  it("prevents /login redirect loops and rejects unsafe redirect targets", async () => {
    expect(resolveAuthRedirect({ from: { pathname: "/login", search: "?a=1", hash: "#x" } })).toBe("/")
    expect(resolveAuthRedirect({ from: { pathname: "/login/callback" } })).toBe("/")
    expect(resolveAuthRedirect({ from: { pathname: "//evil.com/path" } })).toBe("/")
    expect(resolveAuthRedirect({ from: "https://evil.com" })).toBe("/")
    expect(resolveAuthRedirect({ from: "//evil.com" })).toBe("/")
    expect(resolveAuthRedirect({ from: "/knowledge/kb-1?view=chunks#c1" })).toBe("/knowledge/kb-1?view=chunks#c1")

    localStorage.setItem("au.access_token", "test-token")
    renderRoute({
      pathname: "/login",
      state: { from: { pathname: "/login", search: "?next=1", hash: "#loop" } }
    })
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/"))
  })

  it("redirects an already-authenticated user from /login to a safe from target", async () => {
    localStorage.setItem("au.access_token", "test-token")
    renderRoute({
      pathname: "/login",
      state: { from: { pathname: "/agent", search: "?view=list", hash: "#top" } }
    })
    expect(await screen.findByRole("heading", { name: "Agent management", level: 1 })).toBeTruthy()
    expect(screen.getByTestId("location").textContent).toBe("/agent?view=list#top")
  })

  it("clears redirect state on explicit logout so next login lands at root", async () => {
    localStorage.setItem("au.access_token", "test-token")
    vi.mocked(loginUser).mockResolvedValue({
      access_token: "test-token-2",
      token_type: "bearer",
      user
    })
    renderRoute("/agent")
    expect(await screen.findByRole("heading", { name: "Agent management", level: 1 })).toBeTruthy()

    fireEvent.click(screen.getByRole("button", { name: "Open AM User account menu" }))
    fireEvent.click(await screen.findByRole("menuitem", { name: "Log out" }))

    expect(await screen.findByRole("heading", { name: "Welcome back" })).toBeTruthy()
    expect(screen.getByTestId("location").textContent).toBe("/login")

    fireEvent.change(screen.getByRole("textbox", { name: "Email" }), {
      target: { value: "test@example.com" }
    })
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "password123" }
    })
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }))

    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/"))
    expect(screen.queryByRole("heading", { name: "Welcome back" })).toBeNull()
  })

  it("shows the active Agent workspace in the team switcher without fake shortcut hints", async () => {
    localStorage.setItem("au.access_token", "test-token")
    renderRoute("/agent")
    expect(await screen.findByRole("heading", { name: "Agent management", level: 1 })).toBeTruthy()

    const switcher = screen.getByRole("button", { name: "AM" })
    expect(switcher).toBeTruthy()
    fireEvent.click(switcher)
    expect(await screen.findByRole("menuitem", { name: "Sandbox" })).toBeTruthy()
    expect(screen.getByRole("menuitem", { name: "Agent" }).getAttribute("aria-current")).toBe("page")
    expect(screen.queryByText("⌘1")).toBeNull()
    expect(screen.queryByText("⌘2")).toBeNull()
    expect(screen.queryByText("⌘3")).toBeNull()
  })

  it("sets a proper page title and renders a non-link logo on /login", async () => {
    renderRoute("/login")
    expect(await screen.findByRole("heading", { name: "Welcome back" })).toBeTruthy()
    expect(document.title).toBe("Log in · AM")
    expect(screen.queryByRole("link", { name: "AM home" })).toBeNull()
  })

  it("persists collapsed sidebar state across reloads via sidebar_state cookie", async () => {
    localStorage.setItem("au.access_token", "test-token")
    const first = renderRoute("/agent")
    expect(await screen.findByRole("heading", { name: "Agent management", level: 1 })).toBeTruthy()
    const trigger = first.container.querySelector('[data-sidebar="trigger"]') as HTMLButtonElement
    fireEvent.click(trigger)
    expect(first.container.querySelector('[data-slot="sidebar"][data-state]')?.getAttribute("data-state")).toBe("collapsed")
    first.unmount()

    const second = renderRoute("/agent")
    expect(await screen.findByRole("heading", { name: "Agent management", level: 1 })).toBeTruthy()
    expect(second.container.querySelector('[data-slot="sidebar"][data-state]')?.getAttribute("data-state")).toBe("collapsed")
  })

  it("does not create nested main landmarks or duplicate Cmd+B listeners when Settings is open", async () => {
    localStorage.setItem("au.access_token", "test-token")
    const { container } = renderRoute("/agent")
    expect(await screen.findByRole("heading", { name: "Agent management", level: 1 })).toBeTruthy()

    fireEvent.click(screen.getByRole("button", { name: "Open AM User account menu" }))
    fireEvent.click(await screen.findByRole("menuitem", { name: "Settings" }))
    const dialog = screen.getByRole("dialog", { name: "Settings" })
    expect(dialog).toBeTruthy()
    expect(within(dialog).queryByRole("main")).toBeNull()
    expect(screen.getAllByRole("main", { hidden: true })).toHaveLength(1)

    const sidebar = container.querySelector('[data-slot="sidebar"][data-state]')
    expect(sidebar?.getAttribute("data-state")).toBe("expanded")
    fireEvent.keyDown(window, { key: "b", ctrlKey: true })
    expect(sidebar?.getAttribute("data-state")).toBe("collapsed")
  })
})
