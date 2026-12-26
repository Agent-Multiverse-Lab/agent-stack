import type { ThreadDetailResponse } from "@/api/thread";

/** 当前轮次独立于消息分页，旧会话才从历史中恢复最后一个执行段。 */
export function resolveThreadTurn(detail: ThreadDetailResponse) {
  const turn = detail.thread.current_turn;
  if (!turn) {
    const active = detail.active_run;
    const run = active ?? [...detail.messages].reverse().find((item) => item.run)?.run ?? null;
    return { active, run, startedAt: run?.started_at, interaction: detail.pending_interaction };
  }

  const current = turn.current_run;
  const run = current && current.run_id === turn.current_run_id && current.turn_id === turn.id
    ? current
    : null;
  const active = (turn.status === "in_progress" || turn.status === "queued")
    && run && detail.active_run?.run_id === run.run_id
    ? detail.active_run
    : null;
  const interaction = turn.status === "requires_action" && run
    && turn.waitpoint?.run_id === run.run_id
    && detail.pending_interaction?.created_by_run_id === run.run_id
    ? detail.pending_interaction
    : null;
  return { active, run, startedAt: turn.started_at ?? run?.started_at, interaction };
}
