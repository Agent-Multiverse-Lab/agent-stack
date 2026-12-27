import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ThemeProvider } from "next-themes";

import { listAnswerFeedback } from "@/api/answer-feedback";
import { getCooperationSettings, resetCooperationSettings, saveCooperationSettings } from "@/api/cooperation";
import i18n from "@/i18n";
import { Settings } from "@/layouts/MainLayout/components/Settings";
import { installBrowserStubs } from "@/test/browserStubs";

vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ accessToken: null }) }));

vi.mock("@/api/answer-feedback", () => ({ listAnswerFeedback: vi.fn() }));
vi.mock("@/api/cooperation", () => ({
  getCooperationSettings: vi.fn(),
  resetCooperationSettings: vi.fn(),
  saveCooperationSettings: vi.fn(),
}));

const defaults = { max_cooperation_depth: 2, max_cooperation_concurrency: 4, overridden: false };
const admin = { id: 1, uid: "admin", email: "admin@example.test", is_active: true, is_admin: true };

afterEach(() => {
  cleanup();
  document.documentElement.classList.remove("dark", "light");
  window.localStorage.removeItem("am-theme");
  act(() => {
    void i18n.changeLanguage("en");
  });
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it("switches the application language from Settings and persists the choice", async () => {
  installBrowserStubs();
  render(<Settings open close={() => {}} user={null} />);

  expect(within(screen.getByRole("combobox", { name: "Language" })).getByText("English")).toBeTruthy();
  fireEvent.click(screen.getByRole("combobox", { name: "Language" }));
  const chinese = await screen.findByRole("option", { name: "简体中文" });
  fireEvent.keyDown(chinese, { key: "Enter", code: "Enter" });

  expect(screen.getByRole("dialog", { name: "设置" })).toBeTruthy();
  expect(within(screen.getByRole("combobox", { name: "语言" })).getByText("简体中文")).toBeTruthy();
  expect(within(screen.getByRole("combobox", { name: "主题" })).getByText("浅色")).toBeTruthy();
  expect(document.documentElement.lang).toBe("zh-CN");
  expect(window.localStorage.getItem("am-language")).toBe("zh-CN");
});

it("shows the approved Settings sections without unrelated controls", () => {
  installBrowserStubs();
  render(<Settings open close={() => {}} user={null} />);

  const navigation = within(screen.getByLabelText("Settings sections"));
  expect(navigation.getAllByRole("button").map((button) => button.textContent))
    .toEqual(["General", "Account"]);
  expect(screen.getByRole("combobox", { name: "Theme" })).toBeTruthy();
  expect(screen.getByRole("combobox", { name: "Language" })).toBeTruthy();
  expect(screen.queryByRole("switch")).toBeNull();
  for (const label of [
    "Data Controls",
    "About",
    "Show follow-up suggestions",
    "Improve the model",
    "Product",
    "Version",
    "Preview",
  ]) {
    expect(screen.queryByText(label)).toBeNull();
  }
});

it("uses distinct sidebar surfaces with full-width hover and selected fills", () => {
  installBrowserStubs();
  render(<Settings open close={() => {}} user={null} />);

  const sidebar = screen.getByLabelText("Settings sections");
  expect(sidebar.classList.contains("bg-sidebar")).toBe(true);
  expect(sidebar.classList.contains("bg-secondary")).toBe(false);

  for (const button of within(sidebar).getAllByRole("button")) {
    expect(button.classList.contains("w-full")).toBe(true);
    expect(button.classList.contains("hover:bg-sidebar-accent")).toBe(true);
    expect(button.classList.contains("data-active:hover:bg-sidebar-primary")).toBe(true);
    expect(button.classList.contains("focus-visible:ring-2")).toBe(true);
  }

  const general = within(sidebar).getByRole("button", { name: "General" });
  const account = within(sidebar).getByRole("button", { name: "Account" });
  expect(general.getAttribute("aria-current")).toBe("page");
  fireEvent.click(account);
  expect(general.hasAttribute("aria-current")).toBe(false);
  expect(account.getAttribute("aria-current")).toBe("page");
});

it("uses sidebar navigation and preserves the signed-out account state", () => {
  installBrowserStubs();
  render(<Settings open close={() => {}} user={null} />);

  fireEvent.click(screen.getByRole("button", { name: "Account" }));

  expect(screen.getByRole("heading", { name: "Account" })).toBeTruthy();
  expect(
    screen.getByRole("button", { name: "Account" }).hasAttribute("data-active"),
  ).toBe(true);
  expect(screen.getByText("Not logged in")).toBeTruthy();
  expect(screen.getByText("—")).toBeTruthy();
});

it.each([true, false])("displays the real account email and is_active=%s", (isActive) => {
  installBrowserStubs();
  render(<Settings open close={() => {}} user={{
    id: 1,
    uid: "user-1",
    email: "user@example.com",
    is_active: isActive,
    is_admin: false,
  }} />);

  fireEvent.click(screen.getByRole("button", { name: "Account" }));

  const account = within(screen.getByRole("region", { name: "Account" }));
  expect(account.getByText("user@example.com")).toBeTruthy();
  expect(account.getByText("user-1")).toBeTruthy();
  expect(account.getByText("Member")).toBeTruthy();
  expect(screen.getByText(isActive ? "Active" : "Inactive")).toBeTruthy();
  expect(screen.queryByText("Not logged in")).toBeNull();
});

it("shows translated preference descriptions and the signed-in administrator’s identity", async () => {
  installBrowserStubs();
  vi.mocked(getCooperationSettings).mockResolvedValue(defaults);
  await i18n.changeLanguage("zh-CN");
  render(<Settings open close={() => {}} user={admin} />);

  const general = within(screen.getByRole("region", { name: "通用" }));
  expect(general.getByRole("combobox", { name: "主题", description: "跟随系统，或选择浅色或深色模式。" })).toBeTruthy();
  expect(general.getByRole("combobox", { name: "语言", description: "选择界面显示语言。" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "账户" }));
  const account = within(screen.getByRole("region", { name: "账户" }));
  expect(account.getByText("用户 UID").nextElementSibling?.textContent).toBe(admin.uid);
  expect(account.getByText("管理员")).toBeTruthy();
  expect(screen.queryByRole("form")).toBeNull();
});

it("reopens General after closing Account", async () => {
  const section = "Account";
  installBrowserStubs();
  const close = vi.fn();
  const { rerender } = render(<Settings open close={close} user={null} />);

  fireEvent.click(screen.getByRole("button", { name: section }));
  expect(screen.getByRole("heading", { name: section })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(close).toHaveBeenCalledOnce();
  rerender(<Settings open={false} close={close} user={null} />);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

  rerender(<Settings open close={close} user={null} />);

  expect(screen.getByRole("heading", { name: "General" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "General" }).hasAttribute("data-active"))
    .toBe(true);
  expect(screen.getByRole("combobox", { name: "Theme" })).toBeTruthy();
  expect(screen.getByRole("combobox", { name: "Language" })).toBeTruthy();
});

it("applies and persists the selected color theme", async () => {
  installBrowserStubs();
  render(
    <ThemeProvider attribute="class" defaultTheme="light" storageKey="am-theme">
      <Settings open close={() => {}} user={null} />
    </ThemeProvider>,
  );

  expect(within(screen.getByRole("combobox", { name: "Theme" })).getByText("Light")).toBeTruthy();
  fireEvent.click(screen.getByRole("combobox", { name: "Theme" }));
  const dark = await screen.findByRole("option", { name: "Dark" });
  fireEvent.keyDown(dark, { key: "Enter", code: "Enter" });

  await waitFor(() => expect(document.documentElement.classList.contains("dark")).toBe(true));
  expect(window.localStorage.getItem("am-theme")).toBe("dark");
  expect(within(screen.getByRole("combobox", { name: "Theme" })).getByText("Dark")).toBeTruthy();

  fireEvent.click(screen.getByRole("combobox", { name: "Theme" }));
  const light = await screen.findByRole("option", { name: "Light" });
  fireEvent.keyDown(light, { key: "Enter", code: "Enter" });

  await waitFor(() => expect(document.documentElement.classList.contains("dark")).toBe(false));
  expect(window.localStorage.getItem("am-theme")).toBe("light");
  expect(within(screen.getByRole("combobox", { name: "Theme" })).getByText("Light")).toBeTruthy();

  fireEvent.click(screen.getByRole("combobox", { name: "Theme" }));
  const system = await screen.findByRole("option", { name: "System" });
  fireEvent.keyDown(system, { key: "Enter", code: "Enter" });

  expect(window.localStorage.getItem("am-theme")).toBe("system");
  expect(within(screen.getByRole("combobox", { name: "Theme" })).getByText("System")).toBeTruthy();
});

it("only reads cooperation limits for admins with General open", async () => {
  installBrowserStubs();
  vi.mocked(getCooperationSettings).mockResolvedValue(defaults);
  const { rerender } = render(<Settings open={false} close={() => {}} user={admin} />);
  rerender(<Settings open close={() => {}} user={{ ...admin, is_admin: false }} />);
  expect(getCooperationSettings).not.toHaveBeenCalled();
  expect(screen.queryByRole("form", { name: "Session cooperation" })).toBeNull();
  rerender(<Settings open close={() => {}} user={admin} />);
  expect(await screen.findByText("Deployment defaults")).toBeTruthy();
  expect(getCooperationSettings).toHaveBeenCalledTimes(1);
});

it("validates both limits and restores deployment defaults after an override", async () => {
  installBrowserStubs();
  vi.mocked(getCooperationSettings).mockResolvedValue(defaults);
  vi.mocked(saveCooperationSettings).mockImplementation(async (limits) => ({ ...limits, overridden: true }));
  vi.mocked(resetCooperationSettings).mockResolvedValue(defaults);
  render(<Settings open close={() => {}} user={admin} />);
  const depth = await screen.findByRole("spinbutton", { name: "Maximum depth" });
  const concurrency = screen.getByRole("spinbutton", { name: "Concurrent runs per tree" });
  const save = screen.getByRole("button", { name: "Save changes" });
  expect(save.hasAttribute("disabled")).toBe(true);
  fireEvent.change(depth, { target: { value: "0" } });
  for (const value of ["", "0", "-1", "1.5", "2147483648"]) {
    fireEvent.change(concurrency, { target: { value } });
    expect(save.hasAttribute("disabled")).toBe(true);
    expect(concurrency.getAttribute("aria-invalid")).toBe("true");
  }
  fireEvent.change(concurrency, { target: { value: "1" } });
  fireEvent.click(save);
  expect(await screen.findByText("Admin override")).toBeTruthy();
  expect(saveCooperationSettings).toHaveBeenCalledWith({ max_cooperation_depth: 0, max_cooperation_concurrency: 1 });
  fireEvent.click(screen.getByRole("button", { name: "Restore deployment defaults" }));
  expect(await screen.findByText("Deployment defaults")).toBeTruthy();
  expect(screen.getByDisplayValue("2")).toBe(depth);
  expect(screen.getByDisplayValue("4")).toBe(concurrency);
});

it("retries failed settings reads and keeps unsaved input when a write fails", async () => {
  installBrowserStubs();
  vi.mocked(getCooperationSettings).mockRejectedValueOnce(new Error()).mockResolvedValueOnce(defaults);
  vi.mocked(saveCooperationSettings).mockRejectedValueOnce(new Error());
  render(<Settings open close={() => {}} user={admin} />);
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  const depth = await screen.findByRole("spinbutton", { name: "Maximum depth" });
  fireEvent.change(depth, { target: { value: "3" } });
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  expect(await screen.findByText("Unable to save cooperation settings.")).toBeTruthy();
  expect(screen.getByDisplayValue("3")).toBe(depth);
  expect(screen.getByRole("button", { name: "Save changes" }).hasAttribute("disabled")).toBe(false);
});

it.each([false, true])("only opens answer feedback for admins with is_admin=%s", async (isAdmin) => {
  installBrowserStubs();
  vi.mocked(getCooperationSettings).mockResolvedValue(defaults);
  const user = {
    id: 1,
    uid: "user-1",
    email: "user@example.com",
    is_active: true,
    is_admin: isAdmin,
  };
  render(<Settings open close={() => {}} user={user} />);

  const sidebar = within(screen.getByLabelText("Settings sections"));
  expect(sidebar.getAllByRole("button").map((item) => item.textContent))
    .toEqual(isAdmin
      ? ["General", "Account", "API keys", "Environment variables", "Sandbox", "User management", "Department management", "Answer feedback", "Diagnostics", "Web search"]
      : ["General", "Account", "API keys", "Environment variables", "Sandbox"]);
  expect(listAnswerFeedback).not.toHaveBeenCalled();
  if (isAdmin) {
    vi.mocked(listAnswerFeedback).mockResolvedValue({ items: [], next_before: null });
    fireEvent.click(sidebar.getByRole("button", { name: "Answer feedback" }));
    expect(await screen.findByText("No feedback yet.")).toBeTruthy();
  }
});
