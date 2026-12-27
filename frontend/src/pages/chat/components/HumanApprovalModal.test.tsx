import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import "@/test/browserStubs";

import type { InteractionRequired } from "../types";
import { AskUser } from "./AskUser";
import { ToolApprovalModeSelector } from "./ToolApprovalModeSelector";

afterEach(cleanup);

const interaction: InteractionRequired = {
  name: "tool_approval",
  created_by_run_id: "r",
  questions: ["execute", "write_file"].map((name, index) => ({
    question_id: String(index),
    question: index ? '{"file_path":"/memory/test"}' : '{"command":"<script>"}',
    tool_name: name,
    options: [{ label: "批准", value: "approve" }, { label: "拒绝", value: "reject" }],
  })),
};

it("keeps pending calls on close and sends only explicit per-action answers", async () => {
  const submit = vi.fn();
  render(<AskUser interaction={interaction} actor="/root/data" submit={submit} />);
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText("/root/data")).toBeTruthy();
  expect(dialog.getByText(/<script>/)).toBeTruthy();
  fireEvent.click(dialog.getAllByRole("button", { name: "Approve" })[0]);
  fireEvent.click(dialog.getByRole("button", { name: /Submit decisions/ }));
  fireEvent.click(dialog.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(submit).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: /Review tool calls/ }));
  fireEvent.click(screen.getAllByRole("button", { name: "Reject" })[1]);
  fireEvent.click(screen.getByRole("button", { name: /Submit decisions/ }));
  expect(submit).toHaveBeenCalledExactlyOnceWith({ 0: "approve", 1: "reject" });
});

it("never opens a background chat automatically or reuses answers from another interruption", async () => {
  const submit = vi.fn();
  const { rerender } = render(<AskUser interaction={interaction} initiallyOpen={false} submit={submit} />);
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Review tool calls/ }));
  fireEvent.click(screen.getAllByRole("button", { name: "Approve" })[0]);
  rerender(<AskUser interaction={{ ...interaction, created_by_run_id: "new" }} submit={submit} />);
  expect(await screen.findByText("Submit decisions (0/2)")).toBeTruthy();
  expect(submit).not.toHaveBeenCalled();
});

it("identifies the external recipient and possible charges and only allows rejecting an unknown target", async () => {
  const submit = vi.fn();
  const questions = interaction.questions.map((item, i) => ({
    ...item,
    tool_name: i ? "generate_image" : "edit_image",
    question: JSON.stringify({
      image_model: i ? "" : "openai:gpt-image-1",
      arguments: { image_model: "dashscope:qwen-image-2.0", prompt: "edit" },
    }),
  }));
  render(<AskUser interaction={{ ...interaction, questions }} submit={submit} />);
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText(/selected image’s pixels to OpenAI .*may charge/)).toBeTruthy();
  expect(dialog.getByText(/Image provider unavailable/)).toBeTruthy();
  const [edit, generate] = dialog.getAllByRole("button", { name: "Approve" });
  expect(generate.hasAttribute("disabled")).toBe(true);
  fireEvent.click(edit);
  fireEvent.click(dialog.getAllByRole("button", { name: "Reject" })[1]);
  expect(submit).not.toHaveBeenCalled();
  fireEvent.click(dialog.getByRole("button", { name: /Submit decisions/ }));
  expect(submit).toHaveBeenCalledExactlyOnceWith({ 0: "approve", 1: "reject" });
});

it("shows the scope before opting in to trusted tool execution", () => {
  const select = vi.fn();
  render(<ToolApprovalModeSelector mode="default" disabled={false} select={select} placement="top" />);
  fireEvent.click(screen.getByRole("button", { name: "Tool approval mode" }));
  expect(screen.getByRole("menuitemradio", { name: /Ask before running/ }).getAttribute("aria-checked")).toBe("true");
  expect(screen.getByText(/paid image requests/)).toBeTruthy();
  fireEvent.click(screen.getByRole("menuitemradio", { name: /Always trust/ }));
  expect(select).toHaveBeenCalledWith("always_trust");
});
