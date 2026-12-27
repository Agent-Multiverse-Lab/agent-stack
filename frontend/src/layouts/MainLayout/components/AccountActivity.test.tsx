import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { getAccountActivity } from "@/api/auth";
import { clearAccessToken, saveAccessToken } from "@/api/session";
import { AccountActivity } from "./AccountActivity";

vi.mock("@/api/auth", () => ({ getAccountActivity: vi.fn() }));

const daily = {
  daily_message_counts: Array.from({ length: 365 }, (_, index) => ({
    date: new Date(Date.UTC(2026, 0, index + 1)).toISOString().slice(0, 10),
    message_count: index === 0 ? 1 : index === 364 ? 12 : 0,
  })),
};

beforeEach(() => saveAccessToken("current"));
afterEach(() => {
  cleanup();
  clearAccessToken();
  vi.resetAllMocks();
});

it("shows totals and individual Shanghai dates with one keyboard stop for the calendar", async () => {
  vi.mocked(getAccountActivity).mockResolvedValue(daily);
  render(<AccountActivity revision={0} accessToken="current" />);
  const calendar = await screen.findByRole("list", { name: "Daily message counts" });
  const days = Array.from(calendar.querySelectorAll("li"));
  expect(days).toHaveLength(365);
  expect(days[0].style.gridRowStart).toBe("4");
  expect(days.filter((day) => day.tabIndex === 0)).toEqual([days[364]]);
  expect(screen.getByText("13 messages")).toBeTruthy();
  fireEvent.pointerEnter(days[0]);
  expect(screen.getByText("2026-01-01 · 1 message", { selector: "div > span" })).toBeTruthy();
  act(() => days[364].focus());
  fireEvent.keyDown(days[364], { key: "ArrowLeft" });
  expect(document.activeElement).toBe(days[357]);
  expect(screen.getByText("2026-12-24 · 0 messages", { selector: "div > span" })).toBeTruthy();
});

it("retries failures and renders a zero-filled year as empty", async () => {
  vi.mocked(getAccountActivity).mockRejectedValueOnce(new Error()).mockResolvedValueOnce({
    daily_message_counts: daily.daily_message_counts.map((item) => ({ ...item, message_count: 0 })),
  });
  render(<AccountActivity revision={0} accessToken="current" />);
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  expect(await screen.findByText("No messages in the past year.")).toBeTruthy();
});

it("aborts superseded loads and rejects results and new requests after an account switch", async () => {
  let finish!: (value: typeof daily) => void;
  vi.mocked(getAccountActivity).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  const { rerender } = render(<AccountActivity revision={0} accessToken="current" />);
  rerender(<AccountActivity revision={1} accessToken="current" />);
  expect(vi.mocked(getAccountActivity).mock.calls[0][0].aborted).toBe(true);
  saveAccessToken("other");
  await act(async () => finish(daily));
  expect(screen.queryByRole("list")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(getAccountActivity).toHaveBeenCalledTimes(2);
});
