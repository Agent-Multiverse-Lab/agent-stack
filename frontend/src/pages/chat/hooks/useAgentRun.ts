import { useCallback, useEffect, useRef, useState } from "react";

import {
  IDLE_QUEUE_STATE,
  buildAgentRunStreamUrl,
  cancelAgentRun,
  cancelAgentTurn,
  cancelQueuedAgentRunRequest,
  consumeAgentRunStream,
  continueThreadQueue,
  createAgentRun,
  getAgentTurn,
  resumeAgentRun,
  steerQueuedAgentRunRequest,
} from "@/api/agent-run";
import type {
  AgentRunCreateRequest,
  AgentRunStreamEvent,
  QueueStateResponse,
  ThreadRunMetadataResponse,
} from "@/api/agent-run";
import type {
  QueuedRunRequestItem,
  ThreadDetailResponse,
} from "@/api/thread";
import type {
  AgentRunCreateInput,
  HumanQuestion,
  InteractionRequired,
} from "@/pages/chat/types";

interface RunState {
  runId: string | null;
  turnId: string | null;
  runType: string | null;
  runStatus: string | null;
  startedAt: number | null;
  streamUrl: string | null;
  pendingInteraction: InteractionRequired | null;
  queuedRequests: QueuedRunRequestItem[];
  queueState: QueueStateResponse;
  cancelling: boolean;
  resuming: boolean;
  continuingQueue: boolean;
}

type RunStateUpdater = (previous: RunState) => RunState;

/** 创建空的 Run 状态，供 Hook 初始化和切换会话时重置。 */
const initialState = (): RunState => ({
  runId: null,
  turnId: null,
  runType: null,
  runStatus: null,
  startedAt: null,
  streamUrl: null,
  pendingInteraction: null,
  queuedRequests: [],
  queueState: IDLE_QUEUE_STATE,
  cancelling: false,
  resuming: false,
  continuingQueue: false,
});

const activeStatuses = new Set(["pending", "running", "cancel_requested"]);
/** 判断 Run 是否仍需等待执行结果，包含已请求取消但尚未结束的情况。 */
const isActiveStatus = (status: string | null) =>
  Boolean(status && activeStatuses.has(status));

/** 将后端开始时间转换为毫秒时间戳，缺失或无法解析时返回 null。 */
const parseStartedAt = (value: unknown): number | null => {
  const timestamp = typeof value === "string" ? Date.parse(value) : NaN;
  return Number.isFinite(timestamp) ? timestamp : null;
};

/** 检查流事件中的问题和选项结构，确认其可交给提问组件展示。 */
const isHumanQuestion = (value: unknown): value is HumanQuestion =>
  typeof value === "object" &&
  value !== null &&
  "question_id" in value &&
  typeof value.question_id === "string" &&
  "question" in value &&
  typeof value.question === "string" &&
  "options" in value &&
  Array.isArray(value.options) &&
  value.options.every(
    (option: unknown) =>
      typeof option === "object" &&
      option !== null &&
      "label" in option &&
      typeof option.label === "string" &&
      "value" in option &&
      typeof option.value === "string",
  );

/** 识别携带父 Run ID 和有效问题列表的 ask_user 打断事件。 */
const isInteractionRequiredEvent = (
  event: AgentRunStreamEvent,
): event is AgentRunStreamEvent & InteractionRequired & { type: "interrupt" } =>
  event.type === "interrupt" &&
  event.name === "ask_user" &&
  typeof event.created_by_run_id === "string" &&
  Array.isArray(event.questions) &&
  event.questions.length > 0 &&
  event.questions.every(isHumanQuestion);

/** 管理当前会话的 Run 状态、等待区队列状态、待回答交互及各类生命周期操作。 */
export function useAgentRun() {
  const [state, setState] = useState<RunState>(initialState);
  const current = useRef(state);
  const version = useRef(0);
  const resumeOp = useRef(0);
  const continueOp = useRef(0);

  // 终态 SSE 只表示 Run 已停止。刷新页面后也要核实 Turn 的清理进度。
  const [confirmedTurn, setConfirmedTurn] = useState<string | null>(null);
  const verifyingTurn =
    state.runStatus === "cancelled" && state.turnId !== confirmedTurn
      ? state.turnId
      : null;
  const turnCancelling =
    state.runStatus === "cancel_requested" || Boolean(verifyingTurn);

  useEffect(() => {
    if (!verifyingTurn) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    const check = async () => {
      try {
        const turn = await getAgentTurn(verifyingTurn, signal);
        if (signal.aborted) return;
        if (turn.status === "cancelled") {
          setConfirmedTurn(verifyingTurn);
          return;
        }
        timer = window.setTimeout(check, 1000);
      } catch {
        // 查询失败不代表回收成功。保留取消中提示，降低重试频率。
        if (!signal.aborted) timer = window.setTimeout(check, 5000);
      }
    };
    void check();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [verifyingTurn]);

  /** 从 ref 读取最新状态，供异步流程判断响应是否仍属于当前 Run。 */
  const getState = useCallback(() => current.current, []);
  /** 判断当前 Run 是否处于 pending、running 或 cancel_requested 状态。 */
  const isActive = useCallback(
    () => isActiveStatus(current.current.runStatus),
    [],
  );
  /** 判断当前活动 Run 是否支持被 steer（仅 running 的 chat Run）。 */
  const isSteerable = useCallback(
    () =>
      current.current.runStatus === "running" &&
      current.current.runType === "chat",
    [],
  );
  /** 同步更新异步流程读取的状态 ref 和驱动页面渲染的 React state。 */
  const update = useCallback((updater: RunStateUpdater) => {
    const next = updater(current.current);
    current.current = next;
    setState(next);
  }, []);

  /**
   * 提交正文、附件和模型选择，记录返回的 Run ID、状态及订阅地址。
   */
  async function createRun(request: AgentRunCreateInput) {
    const expected = ++version.current;
    const run = await createAgentRun(
      request.query,
      request.agentId,
      request.threadId,
      request.attachmentFileIds,
      request.modelSpec,
      request.dispatchPolicy,
    );
    if (version.current === expected && run.run_id !== null) {
      update((previous) => ({
        ...previous,
        runId: run.run_id,
        turnId: run.turn_id ?? null,
        runType: "chat",
        runStatus: run.status,
        startedAt: null,
        streamUrl: run.stream_url,
        cancelling: false,
        pendingInteraction: null,
      }));
    }
    return run;
  }

  /** 提交父 Run 的回答，切换到新 Resume Run，并清除已提交的待回答交互。 */
  async function resumeRun(
    createdByRunId: string,
    request: AgentRunCreateRequest,
  ) {
    const expected = ++version.current;
    const op = ++resumeOp.current;
    update((previous) => ({ ...previous, resuming: true }));
    try {
      const run = await resumeAgentRun(createdByRunId, request);
      if (version.current === expected) {
        update((previous) => ({
          ...previous,
          runId: run.run_id,
          turnId: run.turn_id ?? null,
          runType: run.run_type,
          runStatus: run.status,
          startedAt: null,
          streamUrl: run.stream_url,
          pendingInteraction: null,
          cancelling: false,
        }));
      }
      return run;
    } finally {
      if (resumeOp.current === op)
        update((previous) => ({ ...previous, resuming: false }));
    }
  }

  /**
   * 从会话详情恢复 Run、等待区状态和待回答交互，优先采用 active_run 和 latest_run，旧服务回退到消息中的最近 Run。
   */
  function restoreRunFromThread(
    detail: ThreadDetailResponse,
  ): ThreadRunMetadataResponse | null {
    version.current += 1;
    const latestRun =
      [...detail.messages].reverse().find((message) => message.run)?.run ??
      null;
    const activeRun = detail.active_run;
    const restored = activeRun ?? detail.latest_run ?? latestRun;
    update((previous) => ({
      ...previous,
      pendingInteraction: detail.pending_interaction,
      queuedRequests: detail.queued_requests ?? [],
      queueState: detail.queue_state ?? IDLE_QUEUE_STATE,
      runId: restored?.run_id ?? null,
      turnId: restored?.turn_id ?? null,
      runType: restored?.run_type ?? null,
      runStatus: restored?.status ?? null,
      startedAt:
        parseStartedAt(restored?.started_at) ??
        (previous.runId === restored?.run_id ? previous.startedAt : null),
      streamUrl: activeRun
        ? buildAgentRunStreamUrl(activeRun.run_id, detail.thread.thread_id)
        : null,
      cancelling:
        previous.runId === restored?.run_id ? previous.cancelling : false,
    }));
    return activeRun;
  }

  /**
   * 订阅当前活动 Run，更新运行状态与提问信息，并将事件交给页面合并消息。
   */
  async function consumeRunStream(
    signal: AbortSignal,
    onMessageEvent: (event: AgentRunStreamEvent) => void | Promise<void>,
  ) {
    const { runId, streamUrl } = getState();
    if (!runId || !streamUrl || !isActive()) return null;
    const endEvent = await consumeAgentRunStream(
      streamUrl,
      signal,
      async (event) => {
        if (getState().runId !== runId) return;
        if (event.type === "status" && typeof event.status === "string") {
          const runStatus = event.status;
          if (getState().runStatus === "cancel_requested" && runStatus === "running") return;
          update((previous) => ({
            ...previous,
            runStatus,
            startedAt:
              previous.startedAt ??
              (runStatus === "running"
                ? parseStartedAt(event.created_at)
                : null),
          }));
        }
        if (isInteractionRequiredEvent(event)) {
          const pendingInteraction: InteractionRequired = {
            name: event.name,
            created_by_run_id: event.created_by_run_id,
            questions: event.questions,
          };
          update((previous) => ({
            ...previous,
            pendingInteraction,
          }));
        }
        await onMessageEvent(event);
      },
    );
    if (getState().runId === runId) {
      await onMessageEvent(endEvent);
      if (getState().runId === runId) {
        update((previous) => ({
          ...previous,
          runStatus: endEvent.status,
          streamUrl: null,
        }));
      }
    }
    return endEvent;
  }

  /** 请求取消当前活动 Run，防止重复点击，并忽略已切换 Run 的迟到响应。 */
  async function cancelCurrentRun() {
    const { runId, turnId, cancelling, runStatus } = getState();
    if (!runId || cancelling || runStatus === "cancel_requested" || !isActive()) return;
    update((previous) => ({ ...previous, cancelling: true }));
    try {
      const response = turnId
        ? await cancelAgentTurn(turnId)
        : await cancelAgentRun(runId);
      if (response.run_id !== runId) return;
      const latest = getState();
      if (latest.runId === runId && isActiveStatus(latest.runStatus)) {
        update((previous) => ({
          ...previous,
          runStatus: response.status,
        }));
      }
    } catch (error) {
      const latest = getState();
      if (latest.runId === runId && isActiveStatus(latest.runStatus)) {
        throw error;
      }
    } finally {
      if (getState().runId === runId)
        update((previous) => ({ ...previous, cancelling: false }));
    }
  }

  /** 更新本地等待区请求列表，供乐观删除、同步或回滚使用。 */
  const setQueuedRequests = useCallback(
    (
      requests:
        | QueuedRunRequestItem[]
        | ((previous: QueuedRunRequestItem[]) => QueuedRunRequestItem[]),
    ) => {
      update((previous) => ({
        ...previous,
        queuedRequests:
          typeof requests === "function"
            ? requests(previous.queuedRequests)
            : requests,
      }));
    },
    [update],
  );

  /** 同步等待区列表与派生状态快照。 */
  const setQueueSnapshot = useCallback(
    (requests: QueuedRunRequestItem[], queueState: QueueStateResponse) => {
      update((previous) => ({
        ...previous,
        queuedRequests: requests,
        queueState,
      }));
    },
    [update],
  );

  /** 逻辑软取消等待区中的指定排队请求。 */
  async function cancelQueuedRequest(requestId: string) {
    return cancelQueuedAgentRunRequest(requestId);
  }

  /** 将等待区请求原地升级为 steer（202）。 */
  async function steerQueuedRequest(requestId: string) {
    return steerQueuedAgentRunRequest(requestId);
  }

  /** 在 paused 状态下按队头顺序恢复派发。 */
  async function continueQueue(threadId: string) {
    const expected = ++version.current;
    const op = ++continueOp.current;
    update((previous) => ({ ...previous, continuingQueue: true }));
    try {
      const result = await continueThreadQueue(threadId);
      if (version.current === expected) {
        update((previous) => ({
          ...previous,
          runId: result.run_id,
          turnId: result.turn_id ?? null,
          runType: "chat",
          runStatus: result.status,
          startedAt: null,
          streamUrl: result.stream_url,
          cancelling: false,
          pendingInteraction: null,
        }));
      }
      return result;
    } finally {
      if (continueOp.current === op) {
        update((previous) => ({ ...previous, continuingQueue: false }));
      }
    }
  }

  /** 清空本地 Run 状态并使在途操作失效，后台执行是否停止由取消接口决定。 */
  function clearRun() {
    version.current += 1;
    resumeOp.current += 1;
    continueOp.current += 1;
    update(() => initialState());
  }

  return {
    state,
    turnCancelling,
    getState,
    isActive,
    isSteerable,
    createRun,
    resumeRun,
    restoreRunFromThread,
    consumeRunStream,
    cancelCurrentRun,
    setQueuedRequests,
    setQueueSnapshot,
    cancelQueuedRequest,
    steerQueuedRequest,
    continueQueue,
    clearRun,
  };
}
