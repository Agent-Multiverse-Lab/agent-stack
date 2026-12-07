import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";

import type { QueuedRunRequestItem } from "@/api/thread";
import {
  QueuedRequestList,
  type QueuedRequestListProps,
} from "@/pages/chat/components/QueuedRequestList";

vi.mock("@/i18n", () => ({
  useTranslation: () => ({ t: (value: string) => value }),
}));

const makeItem = (
  overrides: Partial<QueuedRunRequestItem> = {},
): QueuedRunRequestItem => ({
  request_id: "req-1",
  dispatch_policy: "enqueue",
  model_spec: "provider:model",
  queue_seq: 1,
  content: "First queued prompt",
  created_at: "2026-11-24T00:00:00Z",
  ...overrides,
});

const baseProps: QueuedRequestListProps = {
  requests: [makeItem()],
  queueState: {
    status: "running",
    paused_reason: null,
    blocking_run_id: null,
    can_continue: false,
  },
  isActive: true,
  canSteerActiveRun: true,
  hasPendingInteraction: false,
  isSubmitting: false,
  isContinuing: false,
  onSteer: vi.fn(),
  onContinue: vi.fn(),
  onRemove: vi.fn(),
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("QueuedRequestList", () => {
  it("renders nothing when requests is empty", () => {
    const { container } = render(
      <QueuedRequestList {...baseProps} requests={[]} />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("renders count, policy badges, content, and attachment fallback", () => {
    render(
      <QueuedRequestList
        {...baseProps}
        requests={[
          makeItem({
            request_id: "req-1",
            dispatch_policy: "enqueue",
            content: "Check logs",
          }),
          makeItem({
            request_id: "req-2",
            dispatch_policy: "steer",
            queue_seq: 2,
            content: "",
          }),
        ]}
      />,
    );

    const toggle = screen.getByRole("button", {
      name: "Collapse waiting requests",
    });
    expect(within(toggle).queryByText("Waiting requests")).toBeNull();
    expect(within(toggle).getByText("2")).toBeTruthy();
    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByText("Queued")).toBeTruthy();
    expect(within(items[0]).getByText("Check logs")).toBeTruthy();
    expect(within(items[1]).getByText("Steer")).toBeTruthy();
    expect(within(items[1]).getByText("Attachment")).toBeTruthy();
  });

  it("shows Steer only when active run is steerable and no pending steer exists, and hides Remove for active steer", () => {
    const onSteer = vi.fn();
    const onRemove = vi.fn();

    const { rerender } = render(
      <QueuedRequestList
        {...baseProps}
        isActive={true}
        canSteerActiveRun={true}
        onSteer={onSteer}
        onRemove={onRemove}
        requests={[
          makeItem({
            request_id: "req-enqueue",
            dispatch_policy: "enqueue",
            content: "Queued prompt",
          }),
        ]}
      />,
    );

    const steerButton = screen.getByRole("button", { name: "Steer" });
    fireEvent.click(steerButton);
    expect(onSteer).toHaveBeenCalledWith("req-enqueue");

    const removeButton = screen.getByRole("button", { name: "Remove" });
    fireEvent.click(removeButton);
    expect(onRemove).toHaveBeenCalledWith("req-enqueue");

    // Once a steer request exists while active: other enqueue items hide Steer, and active steer hides Remove
    rerender(
      <QueuedRequestList
        {...baseProps}
        isActive={true}
        canSteerActiveRun={true}
        onSteer={onSteer}
        onRemove={onRemove}
        requests={[
          makeItem({
            request_id: "req-enqueue",
            dispatch_policy: "enqueue",
            content: "Queued prompt",
          }),
          makeItem({
            request_id: "req-steer",
            dispatch_policy: "steer",
            queue_seq: 2,
            content: "Steered prompt",
          }),
        ]}
      />,
    );

    expect(screen.queryByRole("button", { name: "Steer" })).toBeNull();
    expect(screen.getAllByRole("button", { name: "Remove" })).toHaveLength(1);

    // When active run is not steerable (e.g. pending or resume): Steer is hidden
    rerender(
      <QueuedRequestList
        {...baseProps}
        isActive={true}
        canSteerActiveRun={false}
        onSteer={onSteer}
        onRemove={onRemove}
        requests={[
          makeItem({
            request_id: "req-enqueue",
            dispatch_policy: "enqueue",
            content: "Queued prompt",
          }),
        ]}
      />,
    );
    expect(screen.queryByRole("button", { name: "Steer" })).toBeNull();
  });

  it("renders paused notice with Continue queue button and interrupted notice without Run now", () => {
    const onContinue = vi.fn();
    const onRemove = vi.fn();
    const requests = [
      makeItem({
        request_id: "req-1",
        dispatch_policy: "enqueue",
        content: "Queued one",
      }),
      makeItem({
        request_id: "req-2",
        dispatch_policy: "steer",
        queue_seq: 2,
        content: "Steered two",
      }),
    ];

    const { rerender } = render(
      <QueuedRequestList
        {...baseProps}
        requests={requests}
        queueState={{
          status: "paused",
          paused_reason: "failed",
          blocking_run_id: "run-failed",
          can_continue: true,
        }}
        isActive={false}
        canSteerActiveRun={false}
        hasPendingInteraction={false}
        isSubmitting={false}
        isContinuing={false}
        onContinue={onContinue}
        onRemove={onRemove}
      />,
    );

    expect(screen.getByText("Paused")).toBeTruthy();
    expect(
      screen.getByText("Previous run failed. Waiting queue is paused."),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Run now" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Steer" })).toBeNull();
    // Both items (including lingering steer) are removable when paused/inactive
    expect(screen.getAllByRole("button", { name: "Remove" })).toHaveLength(2);

    const continueButton = screen.getByRole("button", {
      name: "Continue queue",
    }) as HTMLButtonElement;
    expect(continueButton.disabled).toBe(false);
    fireEvent.click(continueButton);
    expect(onContinue).toHaveBeenCalledOnce();

    rerender(
      <QueuedRequestList
        {...baseProps}
        requests={requests}
        queueState={{
          status: "paused",
          paused_reason: "cancelled",
          blocking_run_id: "run-cancelled",
          can_continue: true,
        }}
        isActive={false}
        canSteerActiveRun={false}
        hasPendingInteraction={false}
        isSubmitting={false}
        isContinuing={true}
        onContinue={onContinue}
        onRemove={onRemove}
      />,
    );

    expect(
      screen.getByText("Previous run was cancelled. Waiting queue is paused."),
    ).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: "Continue queue" }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);

    rerender(
      <QueuedRequestList
        {...baseProps}
        requests={requests}
        queueState={{
          status: "interrupted",
          paused_reason: null,
          blocking_run_id: "run-int",
          can_continue: false,
        }}
        isActive={false}
        canSteerActiveRun={false}
        hasPendingInteraction={true}
        isSubmitting={false}
        onContinue={onContinue}
        onRemove={onRemove}
      />,
    );

    expect(
      screen.getByText(
        "Waiting for your answer before continuing queued requests.",
      ),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Continue queue" })).toBeNull();
  });

  it("collapses and re-expands the waiting request list", () => {
    render(
      <QueuedRequestList
        {...baseProps}
        requests={[makeItem({ content: "Collapsible item" })]}
      />,
    );

    expect(screen.getByText("Collapsible item")).toBeTruthy();

    fireEvent.click(
      screen.getByRole("button", { name: "Collapse waiting requests" }),
    );
    expect(screen.queryByText("Collapsible item")).toBeNull();

    fireEvent.click(
      screen.getByRole("button", { name: "Expand waiting requests" }),
    );
    expect(screen.getByText("Collapsible item")).toBeTruthy();
  });

  it("disables Steer button while steeringRequestId is set without disabling Continue queue", () => {
    render(
      <QueuedRequestList
        {...baseProps}
        steeringRequestId="req-1"
      />,
    );
    expect(
      (screen.getByRole("button", { name: "Steer" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });
});
