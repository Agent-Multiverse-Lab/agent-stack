import { useCallback, useRef, useState } from "react";

import {
  IDLE_QUEUE_STATE,
  buildAgentRunStreamUrl,
  cancelAgentRun,
  cancelQueuedAgentRunRequest,
  consumeAgentRunStream,
  continueThreadQueue,
  createAgentRun,
  resumeAgentRun,
  steerQueuedAgentRunRequest,
} from "@/api/agent-run";
import type {
  ResumeAnswer,
  AgentRunStreamEvent,
  QueueStateResponse,
  ThreadRunMetadataResponse,
} from "@/api/agent-run";
import { listAccessibleSkills } from "@/api/skill";
import { parseMentionText } from "@/pages/chat/mentions";
import type {
  QueuedRunRequestItem,
  ThreadDetailResponse,
} from "@/api/thread";
import { cancelTurn, resumeTurn } from "@/api/turn";
import type { TurnTarget } from "@/api/turn";
import { resolveThreadTurn } from "@/pages/chat/thread-turn";
import type {
  AgentRunCreateInput,
  HumanQuestion,
  InteractionRequired,
} from "@/pages/chat/types";

interface RunState {
  sessionId: string | null;
  turn: TurnTarget | null;
  waitpointId: string | null;
  runId: string | null;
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
  sessionId: null,
  turn: null,
  waitpointId: null,
  runId: null,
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

/** 识别携带父 Run ID 和有效问题列表的提问与审批等待事件。 */
const isInteractionRequiredEvent = (
  event: AgentRunStreamEvent,
): event is AgentRunStreamEvent & InteractionRequired & { type: "agent.session.turn.interaction.required" } =>
  event.type === "agent.session.turn.interaction.required" &&
  (event.name === "ask_user" || event.name === "tool_approval") &&
  typeof event.created_by_run_id === "string" &&
  Array.isArray(event.questions) &&
  event.questions.length > 0 &&
  event.questions.every(isHumanQuestion);

/** 管理当前会话的 Run 状态、等待区队列状态、待回答交互及各类生命周期操作。 */
async function loadSkillSelection(request: AgentRunCreateInput) {
  const skills = await listAccessibleSkills(request.agentId, AbortSignal.timeout(3000))
    .then((items) => items.map((item) => item.slug))
    .catch(() => undefined);
  const mentions = parseMentionText(request.query).flatMap((part) =>
    part.kind === "mention" && part.type === "skill" && /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(part.value)
      && part.value.length <= 64 ? [part.value] : [],
  );
  return {
    ...(skills !== undefined ? { skills } : {}),
    ...(request.toolApprovalMode === "always_trust" && request.dispatchPolicy !== "steer"
      ? { tool_approval_mode: request.toolApprovalMode } : {}),
    ...(mentions.length ? { preload_skills: [...new Set(mentions)] } : {}),
  };
}

export function useAgentRun() {
  const [state, setState] = useState<RunState>(initialState);
  const current = useRef(state);
  const version = useRef(0);
  const pendingSubmission = useRef<{ fingerprint: string; key: string; selection: ReturnType<typeof loadSkillSelection> } | null>(null);
  const resumeOp = useRef(0);
  const continueOp = useRef(0);

  /** 从 ref 读取最新状态，供异步流程判断响应是否仍属于当前 Run。 */
  const getState = useCallback(() => current.current, []);
  /** 判断当前 Run 是否处于 pending、running 或 cancel_requested 状态。 */
  const isActive = useCallback(
    () => isActiveStatus(current.current.runStatus),
    [],
  );
  /** 有轮次的协作和恢复执行也能在安全点转向。 */
  const isSteerable = useCallback(
    () =>
      current.current.runStatus === "running" &&
      (current.current.runType === "chat" ||
        ((current.current.runType === "resume" || current.current.runType === "subagent") && current.current.turn !== null)),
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
    // 传输失败后重试同一份草稿时沿用回执键，收到回执后再次发送属于新输入。
    const fingerprint = JSON.stringify(request);
    if (pendingSubmission.current?.fingerprint !== fingerprint) {
      pendingSubmission.current = { fingerprint, key: crypto.randomUUID(), selection: loadSkillSelection(request) };
    }
    const submission = pendingSubmission.current;

    const run = await createAgentRun(
      request.query,
      request.threadId,
      request.attachmentFileIds,
      request.dispatchPolicy === "steer" ? undefined : request.modelSpec,
      request.dispatchPolicy,
      submission.key,
      await submission.selection,
    );
    if (pendingSubmission.current === submission) pendingSubmission.current = null;
    if (version.current === expected && run.run_id !== null) {
      update((previous) => ({
        ...previous,
        sessionId: run.thread_id,
        turn: run.turn_id ? { threadId: run.thread_id, turnId: run.turn_id } : null,
        waitpointId: null,
        runId: run.run_id,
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
    request: ResumeAnswer,
  ) {
    const expected = ++version.current;
    const op = ++resumeOp.current;
    update((previous) => ({ ...previous, resuming: true }));
    try {
      const { turn, waitpointId, runId } = getState();
      const { request_id, answers } = request;
      const run = turn && waitpointId && runId === createdByRunId
        ? await resumeTurn(turn, {
            expected_run_id: createdByRunId,
            waitpoint_id: waitpointId,
            request_id,
            answers,
          })
        : await resumeAgentRun(createdByRunId, request);
      if (version.current === expected) {
        update((previous) => ({
          ...previous,
          sessionId: run.thread_id,
          turn: run.turn_id ? { threadId: run.thread_id, turnId: run.turn_id } : null,
          waitpointId: null,
          runId: run.run_id,
          runType: run.run_type,
          runStatus: run.status,
          startedAt: turn && turn.turnId === run.turn_id ? previous.startedAt : null,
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
   * 从轮次恢复正在执行的 Run、整轮计时与有效的人工等待点。
   */
  function restoreRunFromThread(
    detail: ThreadDetailResponse,
  ): ThreadRunMetadataResponse | null {
    version.current += 1;
    const { active: activeRun, run: restored, startedAt, interaction } = resolveThreadTurn(detail);
    update((previous) => ({
      ...previous,
      pendingInteraction: interaction,
      queuedRequests: detail.queued_requests ?? [],
      queueState: detail.queue_state ?? IDLE_QUEUE_STATE,
      sessionId: detail.thread.thread_id,
      turn: restored?.turn_id ? { threadId: detail.thread.thread_id, turnId: restored.turn_id } : null,
      waitpointId: interaction ? detail.thread.current_turn?.waitpoint?.id ?? null : null,
      runId: restored?.run_id ?? null,
      runType: restored?.run_type ?? null,
      runStatus: restored?.status ?? null,
      startedAt:
        parseStartedAt(startedAt) ??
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
    lastEventId?: string,
  ) {
    const { runId, streamUrl } = getState();
    if (!runId || !streamUrl || !isActive()) return null;
    const endEvent = await consumeAgentRunStream(
      streamUrl,
      signal,
      async (event) => {
        if (signal.aborted || getState().runId !== runId || event.run_id !== runId) return;
        if (event.type === "agent.session.turn.started" && typeof event.status === "string") {
          const runStatus = event.status;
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
            waitpointId: typeof event.interrupt_id === "string" ? event.interrupt_id : null,
            pendingInteraction,
          }));
        }
        await onMessageEvent(event);
      },
      lastEventId,
    );
    if (endEvent.run_id !== runId) throw new Error("Request failed");
    if (!signal.aborted && getState().runId === runId) {
      await onMessageEvent(endEvent);
      if (!signal.aborted && getState().runId === runId) {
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
    const { runId, cancelling, turn, sessionId } = getState();
    if (!sessionId || !runId || cancelling || !isActive()) return;
    update((previous) => ({ ...previous, cancelling: true }));
    try {
      const response = turn ? await cancelTurn(turn, runId) : await cancelAgentRun(sessionId, runId);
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
  async function cancelQueuedRequest(threadId: string, requestId: string) {
    return cancelQueuedAgentRunRequest(threadId, requestId);
  }

  /** 将等待区请求原地升级为 steer（202）。 */
  async function steerQueuedRequest(threadId: string, requestId: string) {
    return steerQueuedAgentRunRequest(threadId, requestId);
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
          sessionId: threadId,
          turn: result.turn_id ? { threadId, turnId: result.turn_id } : null,
          waitpointId: null,
          runId: result.run_id,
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
    pendingSubmission.current = null;
    version.current += 1;
    resumeOp.current += 1;
    continueOp.current += 1;
    update(() => initialState());
  }

  return {
    state,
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
