import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { CooperationTree, SessionMember } from "@/api/cooperation";
import { useCooperation } from "../hooks/useCooperation";
import { ChildQuestions } from "./ChildQuestions";
import { CooperationSidebar } from "./CooperationSidebar";

const api = vi.hoisted(() => ({ apiGet: vi.fn(), apiPost: vi.fn() }));
vi.mock("@/api/client", () => ({ apiClient: api }));
vi.mock("@/i18n", () => ({
  useTranslation: () => ({ t: (key: string, args?: { name: string }) => key.replace("{{name}}", args?.name || "") }),
}));
vi.mock("./AgentSessionMessages", () => ({ AgentSessionMessages: ({ threadId }: { threadId: string }) => <p>History {threadId}</p> }));

function member(id: string, status = "completed"): SessionMember {
  return {
    thread_id: id, name: id, agent_id: "leader", title: id, path: id === "root" ? "/root" : "/root/" + id,
    parent_thread_id: id === "root" ? null : "root", turn_id: "turn-" + id, run_id: "run-" + id,
    has_pending_input: false, queue_paused: false, status, waiting_for: status === "waiting" ? "human" : null,
    pending_interaction: status !== "waiting" ? null : {
      name: "ask_user", created_by_run_id: "run-" + id, waitpoint_id: "point-" + id,
      questions: [{ question_id: "color", question: "Pick " + id, options: [{ label: "Blue", value: "blue" }] }],
    },
  };
}
function Workspace() {
  const tree = useCooperation("root", false);
  return (
    <>
      <ChildQuestions tree={tree} showQuestion onOpen={tree.open} />
      <CooperationSidebar tree={tree} />
    </>
  );
}

const command = (id: string) => "/api/v1/agents/sessions/" + id + "/events";
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const tab = (name: string) => screen.getByRole("tab", { name });
let snapshot: CooperationTree;

beforeEach(() => {
  vi.resetAllMocks();
  snapshot = { members: [member("root"), member("writer"), member("research", "running")], stopped: false };
  api.apiGet.mockImplementation(async (path: string) =>
    path.endsWith("/cooperation") ? snapshot : { messages: [] });
  api.apiPost.mockResolvedValue({ status: "queued" });
});
afterEach(cleanup);

it("keeps independent drafts and targets the selected member, including a scoped cancellation", async () => {
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  fireEvent.click(button(/writer/));
  expect(await screen.findByText("History writer")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Message writer"), { target: { value: "Report" } });
  fireEvent.click(tab("Session tree"));
  fireEvent.click(button(/research/));
  fireEvent.change(screen.getByLabelText("Message research"), { target: { value: "Search" } });
  fireEvent.click(button("Cancel task"));
  await waitFor(() => expect(api.apiPost).toHaveBeenCalledWith(command("research"), {
    events: [{ type: "agent.session.input.cancel", expected_run_id: "run-research", turn_id: "turn-research", root_thread_id: "root" }],
  }, expect.objectContaining({ headers: { "Idempotency-Key": expect.any(String) } })));
  fireEvent.click(tab("writer"));
  expect(screen.getByDisplayValue("Report")).toBeTruthy();
  const panel = within(screen.getByRole("complementary"));
  fireEvent.click(panel.getByRole("button", { name: "Send message" }));
  await waitFor(() => expect(api.apiPost).toHaveBeenLastCalledWith(command("writer"), {
    events: [{
      type: "agent.session.input.message", input: [{ role: "user", content: [{ type: "input_text", text: "Report" }] }],
      options: { mode: "follow_up", attachment_file_ids: [] },
    }],
  }, expect.anything()));
  fireEvent.click(button("Close writer"));
  expect(screen.queryByRole("tab", { name: "writer" })).toBeNull();
  fireEvent.click(tab("research"));
  expect(screen.getByDisplayValue("Search")).toBeTruthy();
});

it("retries after a failed tree operation and routes stop and continue to the root", async () => {
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: /Collaboration/ }));
  api.apiPost.mockRejectedValueOnce(new Error("Not accepted"));
  fireEvent.click(button("Stop all"));
  expect(await screen.findByRole("alert")).toBeTruthy();
  snapshot = { members: [member("root"), member("writer", "cancelled")], stopped: true };
  fireEvent.click(button("Stop all"));
  fireEvent.click(await screen.findByRole("button", { name: "Continue all queues" }));
  await waitFor(() => expect(api.apiPost).toHaveBeenCalledTimes(3));
  expect(api.apiPost.mock.calls.slice(1).map(([path, body]) => [path, body.events[0].type])).toEqual([
    [command("root"), "agent.session.tree.stop"], [command("root"), "agent.session.tree.continue"],
  ]);
});

it("opens the requested pending question and keeps the other pending action available", async () => {
  snapshot.members = [member("root"), member("research", "waiting"), member("writer", "waiting")];
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: "/root/writer" }));
  expect(await screen.findByText("Pick writer")).toBeTruthy();
  fireEvent.click(button("/root/research"));
  expect(await screen.findByText("Pick research")).toBeTruthy();
  expect(tab("writer")).toBeTruthy();
  fireEvent.click(button("Close collaboration"));
  expect(screen.queryByRole("complementary")).toBeNull();
  expect(button("/root/writer")).toBeTruthy();
});
