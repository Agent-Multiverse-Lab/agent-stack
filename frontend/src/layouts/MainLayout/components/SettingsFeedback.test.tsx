import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { listAnswerFeedback } from "@/api/answer-feedback";
import { SettingsFeedback } from "./SettingsFeedback";

vi.mock("@/api/answer-feedback", () => ({ listAnswerFeedback: vi.fn() }));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

it("shows only submitted ratings and plain text, retaining the first page during a retry", async () => {
  const record = {
    rating: "like" as const,
    reason: "<a>Great!</a>",
    content: "Private answer",
    uid: "private-owner",
  };
  vi.mocked(listAnswerFeedback)
    .mockResolvedValueOnce({ items: [record], next_before: 20 })
    .mockRejectedValueOnce(new Error("private error"))
    .mockResolvedValueOnce({ items: [{ rating: "dislike", reason: "" }], next_before: null });
  render(<SettingsFeedback />);

  expect(await screen.findByText(record.reason)).toBeTruthy();
  expect(screen.queryByText(record.content)).toBeNull();
  expect(screen.queryByText(record.uid)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Load more" }));
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(screen.queryByText("private error")).toBeNull();
  expect(screen.getByText(record.reason)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("No comment")).toBeTruthy();
  expect(listAnswerFeedback).toHaveBeenLastCalledWith(expect.objectContaining({ before: 20 }));
  expect(screen.getAllByRole("listitem")).toHaveLength(2);
  expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
});

it("discards late responses on filter changes and refreshes the selected rating", async () => {
  let finish!: (result: Awaited<ReturnType<typeof listAnswerFeedback>>) => void;
  vi.mocked(listAnswerFeedback)
    .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }))
    .mockResolvedValue({ items: [], next_before: null });
  render(<SettingsFeedback />);
  fireEvent.click(screen.getByRole("button", { name: "Negative" }));
  expect(await screen.findByText("No matching feedback.")).toBeTruthy();
  await act(async () => finish({ items: [{ rating: "like", reason: "stale" }], next_before: null }));
  expect(screen.queryByText("stale")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(await screen.findByText("No matching feedback.")).toBeTruthy();
  expect(listAnswerFeedback).toHaveBeenLastCalledWith(expect.objectContaining({ rating: "dislike" }));
  fireEvent.click(screen.getByRole("button", { name: "All" }));
  expect(await screen.findByText("No feedback yet.")).toBeTruthy();
  expect(listAnswerFeedback).toHaveBeenLastCalledWith(expect.objectContaining({ rating: undefined }));
});
