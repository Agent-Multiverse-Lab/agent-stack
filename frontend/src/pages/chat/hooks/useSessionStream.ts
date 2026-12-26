import { isAgentRunEndType } from "@/api/agent-session-events";
import { useCallback, useRef } from "react";

import type { AgentRunEndEvent } from "@/api/agent-run";
import { getThreadDetail, type QueuedRunRequestItem } from "@/api/thread";
import { useTranslation } from "@/i18n";
import { useAgentRun } from "./useAgentRun";
import { useThread } from "./useThread";

/** 可被 AbortSignal 立即中断的退避等待，避免切换会话或卸载后泄漏定时器。 */
export function waitWithAbort(ms: number, signal: AbortSignal): Promise<boolean> {
  if (signal.aborted) return Promise.resolve(false);
  return new Promise((resolve) => {
    const onAbort = () => {
      window.clearTimeout(timer);
      resolve(false);
    };
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve(true);
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

interface StreamOptions {
  setError: (message: string) => void;
  onQueue?: (id: string, requests: QueuedRunRequestItem[]) => void;
  onTurnChange?: () => void;
}

interface Subscription {
  sessionId: string;
  runId: string;
  controller: AbortController;
}

/** 页面和每个已打开的成员各持有一个实例。相同 Run 的摘要刷新只更新元数据和队列。 */
export function useSessionStream({ setError, onQueue, onTurnChange }: StreamOptions) {
  const { t } = useTranslation();
  const thread = useThread();
  const run = useAgentRun();
  const operation = useRef(0);
  const subscription = useRef<Subscription | null>(null);
  const pending = useRef<AbortController | null>(null);
  const errorText = (cause: unknown) => cause instanceof Error ? cause.message : t("Request failed");

  const abortStream = useCallback(() => {
    pending.current?.abort();
    pending.current = null;
    subscription.current?.controller.abort();
    subscription.current = null;
  }, []);

  async function loadThreadDetail(id: string, expected: number) {
    pending.current?.abort();
    const request = new AbortController();
    pending.current = request;
    try {
      const detail = await getThreadDetail(id, request.signal);
      if (operation.current !== expected || request.signal.aborted) return null;
      const active = run.restoreRunFromThread(detail);
      thread.setThread(detail.thread);
      const live = subscription.current;
      if (!live || live.sessionId !== id || live.runId !== active?.run_id) {
        live?.controller.abort();
        subscription.current = null;
        thread.resetStream();
        thread.setMessages(detail.messages);
      }
      onQueue?.(id, detail.queued_requests ?? []);
      return active;
    } finally {
      if (pending.current === request) pending.current = null;
    }
  }

  async function monitorRun(id: string, expected: number): Promise<void> {
    const { runId, streamUrl } = run.getState();
    if (operation.current !== expected || !runId || !streamUrl || !run.isActive()) return;
    const previous = subscription.current;
    if (previous?.sessionId === id && previous.runId === runId) return;
    previous?.controller.abort();
    const controller = new AbortController();
    const { signal } = controller;
    subscription.current = { sessionId: id, runId, controller };
    const current = () => !signal.aborted && operation.current === expected;
    let cursor = "";
    let delay = 1000;
    let reconnecting = false;
    try {
      while (current() && run.getState().runId === runId && run.isActive()) {
        // 有游标时保留已显示的文本、推理和工具参数。只有从头重放才清除该段。
        if (!cursor) thread.clearRunStreamMessages(runId);
        let end: AgentRunEndEvent | null = null;
        try {
          end = await run.consumeRunStream(signal, (event) => {
            if (!current()) return;
            thread.applyRunMessageEvent(event, runId);
            cursor = event.id;
            delay = 1000;
            if (reconnecting || isAgentRunEndType(event.type)) setError("");
            reconnecting = false;
            if (event.type === "agent.session.turn.interaction.required") onTurnChange?.();
          }, cursor);
          if (!current() || !end) return;
          onTurnChange?.();
        } catch (cause) {
          if (!current()) return;
          reconnecting = true;
          thread.flushRunStream(runId);
          setError(errorText(cause));
        }

        try {
          await loadThreadDetail(id, expected);
        } catch (cause) {
          if (!current()) return;
          setError(errorText(cause));
        }
        if (operation.current !== expected) return;
        if (run.isActive() && run.getState().runId !== runId) {
          return monitorRun(id, expected);
        }
        if (end?.status === "failed" || run.getState().runStatus === "failed") {
          setError(end?.error || t("Agent execution failed"));
        } else if (!end && !run.isActive()) {
          setError("");
        }
        if (end || !run.isActive() || !(await waitWithAbort(delay, signal))) return;
        delay = Math.min(15000, delay * 2);
      }
    } finally {
      if (subscription.current?.controller === controller) subscription.current = null;
    }
  }

  return { thread, run, operation, abortStream, loadThreadDetail, monitorRun };
}
