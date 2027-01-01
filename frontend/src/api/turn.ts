import type { AgentRunCancelResponse, AgentRunResumeResponse } from "@/api/agent-run";
import { AgentSessionCommandType, sendSessionEvent } from "@/api/agent-session";

export interface TurnTarget {
  threadId: string;
  turnId: string;
}

export const cancelTurn = (target: TurnTarget & { rootThreadId?: string }, runId: string, key?: string) =>
  sendSessionEvent<AgentRunCancelResponse>(target.threadId, {
    type: AgentSessionCommandType.CANCEL, turn_id: target.turnId, expected_run_id: runId,
    ...(target.rootThreadId ? { root_thread_id: target.rootThreadId } : {}),
  }, key);

export interface TurnAnswer {
  root_thread_id?: string;
  expected_run_id: string;
  waitpoint_id: string;
  request_id: string;
  answers: Record<string, string>;
}

export const resumeTurn = (target: TurnTarget, answer: TurnAnswer) =>
  sendSessionEvent<AgentRunResumeResponse>(target.threadId, {
    type: AgentSessionCommandType.RESUME,
    turn_id: target.turnId,
    expected_run_id: answer.expected_run_id,
    waitpoint_id: answer.waitpoint_id,
    ...(answer.root_thread_id ? { root_thread_id: answer.root_thread_id } : {}),
    response: { type: "answer", answers: answer.answers },
  }, answer.request_id);
