import { Button } from "@/components/ui/button";
import { useCallback, useContext, useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState } from "react";
import { cn } from "cn";
import { ArrowDown, Gauge, PanelRight, Square, X } from "lucide-react";
import type { Agent } from "@/types/agent";
import type { CooperationSession } from "@/api/cooperation";

import {
  createThread,
  generateThreadTitle,
  listChatAgents,
  renameThread,
  type QueuedRunRequestItem,
} from "@/api/thread";
import { ApiError } from "@/api/client";
import type { UploadedAttachmentResponse } from "@/api/attachment";
import { Input } from "@/components/ui/input";
import { cancelTurn } from "@/api/turn";
import {
  consumeAgentRunRequestStream,
  getAgentRunRequest,
  getThreadQueueSnapshot,
} from "@/api/agent-run";
import { CooperationQuestions } from "@/pages/chat/components/CooperationQuestions";
import { sessionStatus, type Cooperation } from "@/pages/chat/hooks/useCooperation";
import { AskUser } from "@/pages/chat/components/AskUser";
import { AgentMessageComposer } from "@/pages/chat/components/AgentMessageComposer";
import { QueuedRequestList } from "@/pages/chat/components/QueuedRequestList";
import {
  ChatWorkspaceSidebar,
  type ChatSidebarTab,
} from "@/pages/chat/components/ChatWorkspaceSidebar";
import { contextUsage } from "@/pages/chat/context-usage";
import { useSummaryThreshold } from "@/pages/chat/hooks/useSummaryThreshold";
import { ContextUsagePanel } from "./ContextUsagePanel";
import { ContextUsageRing } from "./ContextUsageRing";
import { inspectMessages } from "@/pages/chat/message-inspection";
import { AgentSessionMessages } from "@/pages/chat/components/AgentSessionMessages";
import { Thinking } from "@/pages/chat/components/Thinking";
import { useSessionStream, waitWithAbort } from "@/pages/chat/hooks/useSessionStream";
import { useAttachments } from "@/pages/chat/hooks/useAttachments";
import { useModel } from "@/context/ModelContext";
import { ProjectContext } from "@/context/projects";
import { NewChatProject } from "@/components/new-chat-project";
import { NewChatKnowledge } from "./NewChatKnowledge";
import { useTranslation } from "@/i18n";

/** 识别切换会话或卸载页面时主动中断请求产生的异常。 */
const isAbortError = (caught: unknown) =>
  caught instanceof DOMException && caught.name === "AbortError";

/** 识别并发晋升导致操作返回 409 冲突并附带 run_id 的响应异常。 */
const isPromotedConflictError = (caught: unknown) =>
  caught instanceof ApiError &&
  caught.status === 409 &&
  typeof caught.data?.run_id === "string";

const REQUEST_SSE_RETRY_BASE_MS = 1000;
const REQUEST_SSE_RETRY_MAX_MS = 15000;
const REQUEST_SSE_STABLE_MS = 30000;
const REQUEST_SSE_MAX_ATTEMPT = Math.ceil(
  Math.log2(REQUEST_SSE_RETRY_MAX_MS / REQUEST_SSE_RETRY_BASE_MS),
);
const REQUEST_SSE_MAX_CONSECUTIVE_FAILURES = 5;
const NON_RECOVERABLE_HTTP_STATUSES = new Set([401, 403, 404]);
const REQUEST_SSE_TERMINAL_EVENTS = new Set([
  "run_created",
  "failed",
  "cancelled",
  "rejected",
  "error",
]);

interface ChatSubmission {
  query: string;
  draft: string;
  attachments: UploadedAttachmentResponse[];
  optimisticMessageId: number;
}

type WorkspaceProps = { tree: Cooperation } & (
  | {
      embedded?: false;
      threadId?: string;
      projectId?: string;
      requestedAgentId?: string;
      onSelectAgent: (id: string) => void;
      onCreated: (id: string) => void;
      onStatus: (current: { id: string; active: boolean }) => void;
    }
  | { embedded: true; session: CooperationSession; focused: boolean }
);

/** 每个会话独立管理草稿、上传、模型、等待区和订阅。路由和协作面板由外层页面持有。 */
export function SessionWorkspace(props: WorkspaceProps) {
  const { tree: cooperation, embedded } = props;
  const projectId = props.embedded ? undefined : props.projectId;
  const session = props.embedded ? props.session : undefined;
  const threadId = props.embedded ? props.session.thread_id : props.threadId;
  const connected = !embedded || cooperation.visible;
  const focused = !props.embedded || props.focused;
  const onStatus = props.embedded ? undefined : props.onStatus;
  const { t } = useTranslation();
  /** 提取可展示的异常消息，未知异常使用统一提示。 */
  const errorText = (caught: unknown) =>
    caught instanceof Error ? caught.message : t("Request failed");
  const modelCatalog = useModel();
  const { models, loading: modelsLoading, selectModel: selectPageModel } = modelCatalog;
  const [localModel, setLocalModel] = useState<string>();
  const [trustedThread, setTrustedThread] = useState<string | null>(null);
  const toolApprovalMode = trustedThread === (threadId ?? "") ? "always_trust" : "default";
  const follow = useRef(true);
  const attachments = useAttachments(errorText);
  const { clearAttachmentError } = attachments;
  const scroller = useRef<HTMLDivElement>(null);
  const pendingScrollRestore = useRef<{ scrollHeight: number; scrollTop: number } | null>(null);
  const requestStreams = useRef<Map<string, AbortController>>(new Map());
  const requestStreamThread = useRef<string | null>(null);
  const threadVersion = useRef(0);
  const submissionInFlight = useRef(false);
  const steeringInFlight = useRef<string | null>(null);
  const [draft, setDraft] = useState("");
  const [knowledgeBaseIds, setKnowledgeBaseIds] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [steeringRequestId, setSteeringRequestId] = useState<string | null>(null);
  const [error, setErrorState] = useState("");
  const setError = useCallback(
    (message: string) => {
      if (message) clearAttachmentError();
      setErrorState(message);
    },
    [clearAttachmentError],
  );
  const dismissError = () => {
    clearAttachmentError();
    setErrorState("");
  };
  const { thread, run, operation, abortStream, loadThreadDetail, monitorRun } =
    useSessionStream({
      setError, onQueue: subscribeQueuedRequests, onTurnChange: embedded ? cooperation.refresh : undefined,
    });
  const [showScroll, setShowScroll] = useState(false);
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [sidebarTab, setSidebarTab] = useState<ChatSidebarTab>("state");

  const [entryAgents, setEntryAgents] = useState<Agent[]>();
  const [catalogFailed, setCatalogFailed] = useState(false);
  const [catalogRevision, setCatalogRevision] = useState(0);
  const requestedAgentId = props.embedded ? undefined : props.requestedAgentId;
  const entryAgent = requestedAgentId
    ? entryAgents?.find((agent) => agent.id === requestedAgentId)
    : entryAgents?.[0];
  const entryAgentId = entryAgent?.id;
  const catalogError = catalogFailed
    ? t("Could not load agents")
    : entryAgents && !entryAgent
      ? requestedAgentId && entryAgents.length
        ? t("This agent is unavailable. Select another agent.")
        : t("No agent is available for chat")
      : "";

  // 仅新对话可选择公开智能体，技能候选和首次提交共用这一选择。
  useEffect(() => {
    setEntryAgents(undefined);
    setCatalogFailed(false);
    if (threadId) return;
    let current = true;
    async function loadEntryAgent() {
      try {
        const agents = await listChatAgents();
        if (current) setEntryAgents(agents);
      } catch {
        if (current) setCatalogFailed(true);
      }
    }
    void loadEntryAgent();
    return () => { current = false; };
  }, [threadId, catalogRevision]);

  /** 关闭不再需要或全部的 Request SSE 订阅。 */
  const abortRequestStreams = (keepIds?: Set<string>) => {
    for (const [requestId, streamController] of requestStreams.current.entries()) {
      if (!keepIds || !keepIds.has(requestId)) {
        streamController.abort();
        requestStreams.current.delete(requestId);
      }
    }
    if (!keepIds) {
      requestStreamThread.current = null;
    }
  };

  /** 持续订阅单条排队请求的 Request SSE；非终态断流或网络异常后退避查询状态并按需重连。 */
  async function monitorQueuedRequest(
    id: string,
    requestId: string,
    streamController: AbortController,
  ) {
    let attempt = 0;
    let consecutiveFailures = 0;
    const isCurrent = () =>
      !streamController.signal.aborted &&
      requestStreams.current.get(requestId) === streamController &&
      requestStreamThread.current === id;

    const handOverDispatchedRun = (runId: string | null) => {
      streamController.abort();
      requestStreams.current.delete(requestId);
      run.setQueuedRequests((items) =>
        items.filter((entry) => entry.request_id !== requestId),
      );
      if (runId && (run.getState().runId !== runId || !run.isActive())) {
        const expectedThreadVersion = threadVersion.current;
        void refreshAndMonitorThread(id).catch((caught) => {
          if (threadVersion.current === expectedThreadVersion && !isAbortError(caught)) {
            setError(errorText(caught));
          }
        });
      }
    };

    const handleTerminalStatus = (errorMessage?: string | null) => {
      streamController.abort();
      requestStreams.current.delete(requestId);
      if (errorMessage !== undefined) {
        setError(errorMessage || t("Queued request failed"));
      }
      const expectedThreadVersion = threadVersion.current;
      void syncQueuedRequests(id, operation.current)
        .then((snapshot) => {
          if (snapshot?.queue.status === "running" && !run.isActive()) {
            return refreshAndMonitorThread(id);
          }
        })
        .catch((caught) => {
          if (
            threadVersion.current === expectedThreadVersion &&
            !isAbortError(caught) &&
            errorMessage === undefined
          ) {
            setError(errorText(caught));
          }
        });
    };

    try {
      while (isCurrent()) {
        let terminalHandled = false;
        let firstEventAt: number | null = null;
        let streamFailed = false;
        let lastError: unknown = null;
        try {
          const lastEvent = await consumeAgentRunRequestStream(
            id,
            requestId,
            streamController.signal,
            async (reqEvent) => {
              if (!isCurrent()) return;
              firstEventAt ??= Date.now();
              if (reqEvent.event === "queued") return;
              if (reqEvent.event === "run_created") {
                terminalHandled = true;
                handOverDispatchedRun(reqEvent.run_id ?? null);
              } else if (reqEvent.event === "failed" || reqEvent.event === "rejected") {
                terminalHandled = true;
                handleTerminalStatus(reqEvent.error ?? null);
              } else if (reqEvent.event === "error") {
                terminalHandled = true;
                handleTerminalStatus(reqEvent.message ?? null);
              } else if (reqEvent.event === "cancelled") {
                terminalHandled = true;
                handleTerminalStatus();
              }
            },
          );
          if (
            terminalHandled ||
            !isCurrent() ||
            (lastEvent && REQUEST_SSE_TERMINAL_EVENTS.has(lastEvent.event))
          ) {
            return;
          }
        } catch (caught) {
          if (isAbortError(caught) || !isCurrent()) return;
          if (
            caught instanceof ApiError &&
            NON_RECOVERABLE_HTTP_STATUSES.has(caught.status)
          ) {
            if (caught.status === 404) {
              handleTerminalStatus();
            } else {
              setError(errorText(caught));
            }
            return;
          }
          streamFailed = true;
          lastError = caught;
          console.warn("Request SSE error:", caught);
        }

        // 每条新连接都会收到初始 queued；仅在连接稳定存活后重置退避，避免快速断流时始终按 1 秒重试。
        if (
          firstEventAt !== null &&
          Date.now() - firstEventAt >= REQUEST_SSE_STABLE_MS
        ) {
          attempt = 0;
          consecutiveFailures = 0;
        }
        const delayMs = Math.min(
          REQUEST_SSE_RETRY_BASE_MS * 2 ** attempt,
          REQUEST_SSE_RETRY_MAX_MS,
        );
        attempt = Math.min(attempt + 1, REQUEST_SSE_MAX_ATTEMPT);
        const shouldContinue = await waitWithAbort(delayMs, streamController.signal);
        if (!shouldContinue || !isCurrent()) return;

        try {
          const latest = await getAgentRunRequest(
            id,
            requestId,
            streamController.signal,
          );
          if (!isCurrent()) return;
          if (latest.status === "dispatched") {
            handOverDispatchedRun(latest.run_id);
            return;
          }
          if (latest.status !== "queued") {
            handleTerminalStatus(
              latest.status === "failed" || latest.status === "rejected"
                ? latest.error
                : undefined,
            );
            return;
          }
          if (streamFailed) {
            consecutiveFailures += 1;
            if (consecutiveFailures >= REQUEST_SSE_MAX_CONSECUTIVE_FAILURES) {
              setError(errorText(lastError));
              return;
            }
          } else {
            consecutiveFailures = 0;
          }
        } catch (statusError) {
          if (isAbortError(statusError) || !isCurrent()) return;
          if (
            statusError instanceof ApiError &&
            NON_RECOVERABLE_HTTP_STATUSES.has(statusError.status)
          ) {
            if (statusError.status === 404) {
              handleTerminalStatus();
            } else {
              setError(errorText(statusError));
            }
            return;
          }
          consecutiveFailures += 1;
          console.warn("Request status check error:", statusError);
          if (consecutiveFailures >= REQUEST_SSE_MAX_CONSECUTIVE_FAILURES) {
            setError(errorText(statusError));
            return;
          }
        }
      }
    } finally {
      if (requestStreams.current.get(requestId) === streamController) {
        requestStreams.current.delete(requestId);
      }
    }
  }

  /** 为当前会话等待区中尚未订阅的请求建立 Request SSE，在派发或终态时自动同步页面。 */
  function subscribeQueuedRequests(id: string, requests: QueuedRunRequestItem[]) {
    if (requestStreamThread.current !== id) {
      abortRequestStreams();
      requestStreamThread.current = id;
    }
    const keepIds = new Set(requests.map((item) => item.request_id));
    abortRequestStreams(keepIds);

    for (const item of requests) {
      if (requestStreams.current.has(item.request_id)) continue;
      const streamController = new AbortController();
      requestStreams.current.set(item.request_id, streamController);
      void monitorQueuedRequest(id, item.request_id, streamController);
    }
  }

  /** 仅在版本仍匹配时拉取轻量等待区快照并同步 Request SSE，避免覆盖流式消息。 */
  async function syncQueuedRequests(id: string, expected: number) {
    const snapshot = await getThreadQueueSnapshot(id);
    if (operation.current !== expected) return null;
    const items: QueuedRunRequestItem[] = snapshot.requests.map((entry) => ({
      request_id: entry.request_id,
      dispatch_policy: entry.dispatch_policy,
      model_spec: entry.model_spec,
      queue_seq: entry.queue_seq,
      content: entry.content,
      created_at: entry.created_at,
    }));
    run.setQueueSnapshot(items, snapshot.queue);
    subscribeQueuedRequests(id, items);
    return snapshot;
  }

  /** 使旧会话及附件上传的在途操作失效，重置流合并状态并断开旧订阅。 */
  const invalidate = () => {
    operation.current++;
    threadVersion.current++;
    pendingScrollRestore.current = null;
    attachments.invalidate();
    thread.resetStream();
    abortStream();
    abortRequestStreams();
  };

  /** 切换到指定会话，重置本地输入和 Run 状态，加载详情后接续已有活动 Run。 */
  async function loadThread(id: string) {
    const expected = ++operation.current;
    threadVersion.current++;
    pendingScrollRestore.current = null;
    attachments.reset();
    follow.current = true;
    abortStream();
    abortRequestStreams();
    run.clearRun();
    thread.resetThread();
    setDraft("");
    submissionInFlight.current = false;
    steeringInFlight.current = null;
    setSubmitting(false);
    setSteeringRequestId(null);
    setLoading(true);
    setError("");
    try {
      const activeRun = await loadThreadDetail(id, expected);
      if (activeRun && run.isActive()) void monitorRun(id, expected);
    } catch (caught) {
      if (operation.current === expected && !isAbortError(caught)) {
        thread.resetThread();
        setError(errorText(caught));
      }
    } finally {
      if (operation.current === expected) setLoading(false);
    }
  }

  /** 根据路由进入新会话空白页，或加载被打开的已有会话。 */
  const onRouteChange = useEffectEvent((id?: string) => {
    setKnowledgeBaseIds([]);
    if (!id || id !== thread.getState().thread?.thread_id) setTrustedThread(null);
    if (!id) {
      invalidate();
      run.clearRun();
      thread.resetThread();
      attachments.reset();
      setDraft("");
      setLoading(false);
      submissionInFlight.current = false;
      steeringInFlight.current = null;
      setSubmitting(false);
      setSteeringRequestId(null);
      setError("");
    } else if (thread.getState().thread?.thread_id !== id) {
      void loadThread(id);
    }
  });
  /** 页面卸载时使在途操作失效，并关闭当前事件订阅。 */
  const onUnmount = useEffectEvent(() => invalidate());
  const boundModelSpec = thread.state.thread?.config_snapshot?.model_spec;
  const selectedModelId = embedded
    ? localModel ?? (typeof boundModelSpec === "string" ? boundModelSpec : "")
    : modelCatalog.selectedModelId;
  const selectModel = embedded ? setLocalModel : selectPageModel;
  useEffect(() => {
    if (!embedded && typeof boundModelSpec === "string" && boundModelSpec) selectPageModel(boundModelSpec);
  }, [embedded, boundModelSpec, thread.state.thread?.thread_id, selectPageModel]);

  // 初次打开只读取一次。其他标签仍在运行时，摘要变化不能清空草稿或打断原有流。
  const syncTab = useEffectEvent(async (id: string) => {
    const expected = operation.current;
    if (submissionInFlight.current || run.getState().resuming) return;
    try {
      const current = await loadThreadDetail(id, expected);
      if (operation.current !== expected) return;
      setError("");
      if (current && run.isActive()) void monitorRun(id, expected);
    } catch (cause) {
      if (operation.current === expected && !isAbortError(cause)) setError(errorText(cause));
    }
  });
  const disconnect = useEffectEvent(() => {
    operation.current++;
    threadVersion.current++;
    submissionInFlight.current = false;
    steeringInFlight.current = null;
    setSubmitting(false);
    setSteeringRequestId(null);
    abortStream();
    abortRequestStreams();
    thread.resetStream();
  });
  useEffect(() => {
    if (!embedded) onRouteChange(threadId);
    else if (connected) return () => disconnect();
  }, [threadId, embedded, connected]);
  useEffect(() => {
    if (connected && embedded && threadId) void syncTab(threadId);
  }, [threadId, embedded, connected, session?.run_id, session?.turn_id, session?.status,
    session?.waiting_for, session?.has_pending_input, session?.queue_paused, session?.pending_interaction?.waitpoint_id]);
  useEffect(() => () => onUnmount(), []);
  useLayoutEffect(() => {
    const anchor = pendingScrollRestore.current;
    const element = scroller.current;
    if (!anchor || !element) return;
    pendingScrollRestore.current = null;
    element.scrollTop = anchor.scrollTop + (element.scrollHeight - anchor.scrollHeight);
  }, [thread.state.messages]);
  useEffect(() => {
    const element = scroller.current;
    if (element && focused && follow.current) {
      element.scrollTo?.({ top: element.scrollHeight, behavior: "auto" });
      setShowScroll(false);
    }
  }, [focused, thread.state.messages, run.state.pendingInteraction]);

  /** 加载更早一页历史消息，并在前置插入后保持当前阅读滚动位置。 */
  async function handleLoadEarlier() {
    follow.current = false;
    try {
      await thread.loadEarlierMessages({
        onBeforePrepend: () => {
          const element = scroller.current;
          if (!element) return;
          pendingScrollRestore.current = {
            scrollHeight: element.scrollHeight,
            scrollTop: element.scrollTop,
          };
        },
      });
    } catch (caught) {
      if (!isAbortError(caught)) {
        setError(errorText(caught));
      }
    }
  }

  /** 将当前会话标题复制到编辑草稿，并打开标题编辑框。 */
  function startTitleEdit() {
    const current = thread.getState().thread;
    if (!current) return;
    setTitleDraft(current.title);
    setEditingTitle(true);
  }

  /** 保存非空且已修改的标题，成功后通知会话导航刷新标题。 */
  async function saveTitle() {
    const current = thread.getState().thread;
    const next = titleDraft.trim();
    setEditingTitle(false);
    if (!current || !next || next === current.title) return;
    try {
      const updated = await renameThread(current.thread_id, next);
      thread.setThread({ ...current, title: updated.title });
      window.dispatchEvent(new Event("thread-title-updated"));
    } catch (caught) {
      setError(errorText(caught));
    }
  }

  /**
   * 检查输入和附件上传状态，插入临时用户消息并清空输入框。
   * 返回用于提交及失败恢复的正文、附件和草稿快照；不能提交时返回 null。
   */
  function beginSubmission(): ChatSubmission | null {
    follow.current = true;
    const attachmentState = attachments.getState();
    const query = draft.trim();
    const selectedAttachments = [...attachmentState.attachments];
    if (
      (!query && selectedAttachments.length === 0) ||
      attachmentState.uploadingCount > 0 ||
      submissionInFlight.current
    )
      return null;

    const createdAt = new Date().toISOString();
    const optimisticMessageId = thread.addOptimisticMessage({
      role: "user",
      content: query,
      image_content: null,
      message_type: selectedAttachments.length
        ? query
          ? "multimodal"
          : "attachment"
        : "text",
      status: "pending",
      request_id: null,
      run: null,
      attachments: selectedAttachments.map((attachment) => ({
        file_id: attachment.file_id,
        file_name: attachment.file_name,
        content_type: attachment.content_type,
        file_size: attachment.file_size,
        available: true,
        access_url: attachment.access_url,
      })),
      created_at: createdAt,
      updated_at: createdAt,
    });
    setDraft("");
    attachments.clearAttachments();
    attachments.clearAttachmentError();
    submissionInFlight.current = true;
    setSubmitting(true);
    setError("");
    return {
      query,
      draft,
      attachments: selectedAttachments,
      optimisticMessageId,
    };
  }

  /** 创建 Run 未成功返回时移除临时消息，并恢复本次提交的草稿和附件。 */
  function rollbackSubmission(submission: ChatSubmission) {
    thread.removeOptimisticMessage(submission.optimisticMessageId);
    setDraft(submission.draft);
    attachments.setAttachments(submission.attachments);
  }

  /** 刷新会话详情并切流监控当前（或新晋升）的活动 Run。 */
  async function refreshAndMonitorThread(threadId: string) {
    const expected = ++operation.current;
    abortStream();
    const activeRun = await loadThreadDetail(threadId, expected);
    if (operation.current === expected && activeRun && run.isActive()) {
      void monitorRun(threadId, expected);
    }
  }

  /** 在会话运行中以 enqueue 或 steer 即时请求后端落库，返回 200 时直接切流到新 Run。 */
  async function sendBusySubmission(packet: {
    query: string;
    attachments: UploadedAttachmentResponse[];
    dispatchPolicy: "enqueue" | "steer";
  }) {
    const currentThread = thread.getState().thread;
    if (!currentThread || submissionInFlight.current) return false;
    const submittedThreadVersion = threadVersion.current;
    let activeExpected = operation.current;
    submissionInFlight.current = true;
    setSubmitting(true);
    setError("");
    try {
      const result = await run.createRun({
        query: packet.query,
        agentId: currentThread.agent_id,
        threadId: currentThread.thread_id,
        attachmentFileIds: packet.attachments.map((item) => item.file_id),
        modelSpec: selectedModelId || undefined,
        dispatchPolicy: packet.dispatchPolicy,
        toolApprovalMode,
      });
      if (threadVersion.current !== submittedThreadVersion) return false;
      cooperation.refresh();
      if (result.status === "rejected") {
        setError(("error" in result && result.error) || t("Request failed"));
        return false;
      }
      follow.current = true;
      // 同一会话的 Request SSE 切流不使本次提交失效。
      activeExpected = operation.current;
      setDraft("");
      attachments.clearAttachments();
      attachments.clearAttachmentError();
      if (result.run_id !== null) {
        activeExpected = ++operation.current;
        abortStream();
        const activeRun = await loadThreadDetail(
          currentThread.thread_id,
          activeExpected,
        );
        if (operation.current !== activeExpected) return false;
        if (result.status === "failed") setError(t("Agent execution failed"));
        if (activeRun && run.isActive()) {
          void monitorRun(currentThread.thread_id, activeExpected);
        }
      } else {
        await syncQueuedRequests(currentThread.thread_id, activeExpected);
      }
      return true;
    } catch (caught) {
      if (threadVersion.current === submittedThreadVersion && !isAbortError(caught)) {
        setError(errorText(caught));
      }
      return false;
    } finally {
      if (threadVersion.current === submittedThreadVersion) {
        submissionInFlight.current = false;
        setSubmitting(false);
      }
    }
  }

  /**
   * 处理普通发送：需要时先创建会话，再提交 chat Run、刷新消息并订阅事件。
   * 运行中无论是 enqueue 还是 steer 均立即发送 会话事件接口 持久化到数据库等待区。
   */
  async function submit(dispatchPolicy: "enqueue" | "steer" = "enqueue") {
    if (!threadId && !entryAgentId) return;
    if (run.getState().pendingInteraction || (threadId && thread.getState().thread?.thread_id !== threadId)) return;
    if (run.isActive() || run.getState().queuedRequests.length > 0) {
      const currentThread = thread.getState().thread;
      const selected = [...attachments.getState().attachments];
      const query = draft.trim();
      if (
        !currentThread ||
        submissionInFlight.current ||
        attachments.getState().uploadingCount > 0 ||
        (!query && selected.length === 0)
      ) {
        return;
      }
      await sendBusySubmission({
        query,
        attachments: selected,
        dispatchPolicy: run.isActive() ? dispatchPolicy : "enqueue",
      });
      return;
    }
    const isFirstMessage = thread.getState().messages.length === 0;
    const submission = beginSubmission();
    if (!submission) return;
    const submittedThreadVersion = threadVersion.current;
    const expected = ++operation.current;
    abortStream();
    let runCreated = false;
    try {
      let currentThread = thread.getState().thread;
      if (!currentThread) {
        if (props.embedded) throw new Error(t("Session is unavailable"));
        if (!entryAgentId) throw new Error(t("No agent is available for chat"));
        const sessionArgs = [entryAgentId, selectedModelId || undefined, projectId] as const;
        const created = knowledgeBaseIds.length
          ? await createThread(...sessionArgs, undefined, knowledgeBaseIds)
          : await createThread(...sessionArgs);
        if (operation.current !== expected) return;
        currentThread = created;
        if (toolApprovalMode === "always_trust") setTrustedThread(created.thread_id);
        thread.setThread(currentThread);
        window.dispatchEvent(new Event("thread-title-updated"));
        if (threadId !== created.thread_id) props.onCreated(created.thread_id);
      }
      if (operation.current !== expected) return;
      const createdRun = await run.createRun({
        query: submission.query,
        agentId: currentThread.agent_id,
        threadId: currentThread.thread_id,
        attachmentFileIds: submission.attachments.map((item) => item.file_id),
        toolApprovalMode,
        modelSpec: selectedModelId || undefined,
      });
      if (operation.current !== expected) return;
      if (createdRun.status === "rejected") {
        throw new Error(("error" in createdRun && createdRun.error) || t("Request failed"));
      }
      runCreated = true;
      cooperation.refresh();
      if (!embedded && isFirstMessage && submission.query) {
        void updateTitle(currentThread.thread_id, submission.query);
      }
      try {
        await loadThreadDetail(currentThread.thread_id, expected);
      } catch (caught) {
        if (operation.current === expected && !isAbortError(caught)) {
          setError(errorText(caught));
        }
      }
      if (operation.current !== expected) return;
      if (createdRun.status === "failed")
        setError(t("Agent execution failed"));
      void monitorRun(currentThread.thread_id, expected);
    } catch (caught) {
      if (operation.current === expected && !isAbortError(caught)) {
        setError(errorText(caught));
        if (!runCreated) rollbackSubmission(submission);
      }
    } finally {
      if (threadVersion.current === submittedThreadVersion) {
        submissionInFlight.current = false;
        setSubmitting(false);
      }
    }
  }

  /** 乐观移除等待区条目并调用逻辑软取消接口；409 已晋升时自动接入新 Run，其余失败回滚。 */
  async function removeQueuedRequest(requestId: string) {
    const currentThread = thread.getState().thread;
    if (!currentThread) return;
    const expected = operation.current;
    const previous = run.getState().queuedRequests;
    run.setQueuedRequests((items) =>
      items.filter((item) => item.request_id !== requestId),
    );
    setError("");
    try {
      await run.cancelQueuedRequest(currentThread.thread_id, requestId);
      if (operation.current !== expected) return;
      const snapshot = await syncQueuedRequests(currentThread.thread_id, expected);
      if (
        operation.current === expected &&
        snapshot?.queue.status === "running" &&
        !run.isActive()
      ) {
        await refreshAndMonitorThread(currentThread.thread_id);
      }
    } catch (caught) {
      if (operation.current !== expected || isAbortError(caught)) return;
      if (isPromotedConflictError(caught)) {
        try {
          await refreshAndMonitorThread(currentThread.thread_id);
        } catch (refreshCaught) {
          if (!isAbortError(refreshCaught)) {
            setError(errorText(refreshCaught));
          }
        }
        return;
      }
      run.setQueuedRequests(previous);
      setError(errorText(caught));
    }
  }

  /** 将等待区请求原地升级为 steer（202），仅锁定转向按钮而不禁用底部输入框。 */
  async function steerQueuedRequest(requestId: string) {
    const currentThread = thread.getState().thread;
    if (!currentThread || submissionInFlight.current || steeringInFlight.current !== null) return;
    const submittedThreadVersion = threadVersion.current;
    const activeExpected = operation.current;
    steeringInFlight.current = requestId;
    setSteeringRequestId(requestId);
    setError("");
    try {
      await run.steerQueuedRequest(currentThread.thread_id, requestId);
      if (
        threadVersion.current !== submittedThreadVersion ||
        operation.current !== activeExpected
      ) {
        return;
      }
      await syncQueuedRequests(currentThread.thread_id, activeExpected);
    } catch (caught) {
      if (
        threadVersion.current !== submittedThreadVersion ||
        operation.current !== activeExpected ||
        isAbortError(caught)
      ) {
        return;
      }
      if (isPromotedConflictError(caught)) {
        try {
          await refreshAndMonitorThread(currentThread.thread_id);
        } catch (refreshCaught) {
          if (!isAbortError(refreshCaught)) {
            setError(errorText(refreshCaught));
          }
        }
        return;
      }
      setError(errorText(caught));
      try {
        await syncQueuedRequests(currentThread.thread_id, activeExpected);
      } catch {
        // 同步失败时不覆盖已记录的业务错误提示。
      }
    } finally {
      if (threadVersion.current === submittedThreadVersion) {
        steeringInFlight.current = null;
        setSteeringRequestId(null);
      }
    }
  }

  /** 在 paused 状态下按队头顺序恢复派发并切入新 Run 事件流。 */
  async function handleContinueQueue() {
    const currentThread = thread.getState().thread;
    if (
      !currentThread ||
      submissionInFlight.current ||
      run.getState().continuingQueue
    ) {
      return;
    }
    const expected = ++operation.current;
    abortStream();
    setError("");
    try {
      const continued = await run.continueQueue(currentThread.thread_id);
      cooperation.refresh();
      if (operation.current !== expected) return;
      const activeRun = await loadThreadDetail(currentThread.thread_id, expected);
      if (operation.current !== expected) return;
      if (continued.status === "failed") {
        setError(t("Agent execution failed"));
      }
      if (activeRun && run.isActive()) {
        void monitorRun(currentThread.thread_id, expected);
      }
    } catch (caught) {
      if (operation.current !== expected || isAbortError(caught)) return;
      setError(errorText(caught));
      try {
        await syncQueuedRequests(currentThread.thread_id, expected);
      } catch {
        // 同步失败时不覆盖已展示的继续失败提示。
      }
    }
  }

  /** 根据首条正文生成并保存会话标题，再通知导航刷新；失败记录到控制台。 */
  async function updateTitle(id: string, query: string) {
    try {
      const { title } = await generateThreadTitle(id, query);
      const updated = await renameThread(id, title);
      const current = thread.getState().thread;
      if (current?.thread_id === id) {
        thread.setThread({ ...current, title: updated.title });
      }
      window.dispatchEvent(new Event("thread-title-updated"));
    } catch (caught) {
      console.error("Failed to update session title", caught);
    }
  }

  /** 将停止操作交给 Run Hook，取消请求失败时在页面展示错误。 */
  async function cancel() {
    setError("");
    try {
      if (session?.status === "waiting" && session.turn_id && session.run_id) {
        await cancelTurn({ threadId: session.thread_id, turnId: session.turn_id }, session.run_id);
      } else {
        await run.cancelCurrentRun();
      }
      cooperation.refresh();
    } catch (caught) {
      setError(errorText(caught));
    }
  }

  /** 提交当前等待点的回答，随后订阅接续执行。 */
  async function submitResume(answers: Record<string, string>) {
    const interaction = run.getState().pendingInteraction;
    const currentThread = thread.getState().thread;
    if (!interaction || !currentThread || run.getState().resuming) return;
    const expected = ++operation.current;
    abortStream();
    setError("");
    try {
      await run.resumeRun(interaction.created_by_run_id, {
        thread_id: currentThread.thread_id,
        request_id: crypto.randomUUID(),
        answers,
      });
      if (operation.current === expected) {
        cooperation.refresh();
        await monitorRun(currentThread.thread_id, expected);
      }
    } catch (caught) {
      if (operation.current === expected && !isAbortError(caught)) {
        setError(errorText(caught));
      }
    }
  }

  const threadState = thread.state;
  const history = useMemo(
    () => inspectMessages(threadState.messages, threadState.thread?.thread_id),
    [threadState.messages, threadState.thread?.thread_id],
  );
  const attachmentState = attachments.state;
  const runState = run.state;
  const active = run.isActive();
  const loadedId = !loading && threadState.thread?.thread_id === threadId ? threadId ?? "" : "";
  const showUsage = !embedded && Boolean(loadedId);
  const threshold = useSummaryThreshold(showUsage && history.latest ? threadState.thread?.agent_id : undefined);
  const usage = contextUsage(history.latest, threshold);
  const setThreadProject = useContext(ProjectContext)?.setThreadProject;
  const boundProjectId = threadState.thread?.project_id ?? null;
  useEffect(() => {
    if (embedded || !threadId || !setThreadProject || (!loading && !loadedId)) return;
    setThreadProject({ threadId, projectId: loading ? undefined : boundProjectId });
    return () => setThreadProject(null);
  }, [embedded, threadId, loading, loadedId, boundProjectId, setThreadProject]);
  useEffect(() => {
    onStatus?.({ id: loadedId, active });
  }, [onStatus, loadedId, active]);
  useEffect(() => {
    if (!embedded && cooperation.visible) setSidebarOpen(false);
  }, [embedded, cooperation.visible]);
  // 整树操作也可能由其他会话发起。根页面有积压时，单独同步它的队列和订阅。
  const pageSession = !embedded && cooperation.sessions.find((item) => item.thread_id === loadedId);
  const queuePaused = pageSession ? pageSession.queue_paused : undefined;
  const syncPageQueue = useEffectEvent(() => {
    if (!loadedId || !run.getState().queuedRequests.length || submissionInFlight.current) return;
    void syncQueuedRequests(loadedId, operation.current).catch((cause) => {
      if (thread.getState().thread?.thread_id === loadedId && !isAbortError(cause)) setError(errorText(cause));
    });
  });
  useEffect(() => {
    if (queuePaused !== undefined) syncPageQueue();
  }, [queuePaused]);
  useEffect(() => {
    setSidebarOpen(false);
  }, [threadId]);

  function togglePanel(tab: ChatSidebarTab) {
    cooperation.close();
    setSidebarOpen(!sidebarOpen || sidebarTab !== tab);
    setSidebarTab(tab);
  }

  const canSteerActiveRun = run.isSteerable();
  const hasPendingSteer = runState.queuedRequests.some(
    (item) => item.dispatch_policy === "steer",
  );
  const pending = runState.pendingInteraction;
  const inputDisabled =
    loading ||
    !focused || Boolean(threadId && !loadedId) ||
    runState.cancelling ||
    runState.resuming ||
    Boolean(pending) ||
    submitting;
  const docked = embedded || Boolean(threadId) || active || threadState.messages.length > 0 || Boolean(pending);
  const displayedError = attachmentState.uploadError || error;
  const agentSessionTitle = threadState.thread?.title || t("Untitled Session");
  const stateMargin = !embedded && sidebarOpen && sidebarTab === "state" && "@min-[1060px]/workspace:mr-[356px]";
  const statusLabel = active
    ? t("In progress")
    : pending
      ? t("Interrupted")
      : runState.runStatus === "failed" || Boolean(displayedError)
        ? t("Failed")
        : runState.runStatus === "cancelled"
          ? t("Cancelled")
          : pageSession ? t(sessionStatus(pageSession)) : t("Active");
  const statusDotClass = active
    ? "bg-primary animate-pulse motion-reduce:animate-none"
    : pending
      ? "bg-warning"
      : runState.runStatus === "failed" || Boolean(displayedError)
        ? "bg-destructive"
        : runState.runStatus === "cancelled"
          ? "bg-muted-foreground"
          : "bg-success";

  return (
    <>
      <div className="relative flex h-full min-h-0 min-w-0 flex-1 flex-col">
        {session ? (
          <header className="flex h-10 shrink-0 items-center gap-2 border-b px-3 text-xs text-muted-foreground">
            <span className="min-w-0 flex-1 truncate" title={session.path}>{session.path}</span>
            <span>{t(sessionStatus(session))}</span>
            {session.status === "waiting" && session.turn_id && session.run_id && (
              <Button variant="ghost" size="icon-xs" aria-label={t("Cancel task")} onClick={() => void cancel()}>
                <Square />
              </Button>
            )}
          </header>
        ) : threadId ? (
          <header className="flex h-10 shrink-0 items-center justify-between gap-2 border-b bg-card pr-2 pl-4">
            <div className="flex min-w-0 items-center gap-2">
              {editingTitle ? (
                <Input
                  value={titleDraft}
                  onChange={(event) => setTitleDraft(event.target.value)}
                  onBlur={() => void saveTitle()}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                      event.preventDefault();
                      void saveTitle();
                    }
                    if (event.key === "Escape") setEditingTitle(false);
                  }}
                  autoFocus
                  maxLength={255}
                  aria-label={t("Session title")}
                  className="h-7 w-[min(42vw,360px)] text-sm"
                />
              ) : (
                <h2 className="min-w-0 max-w-[200px] truncate text-sm font-normal">
                  <Button
                    type="button"
                    variant="ghost"
                    disabled={!threadState.thread}
                    className="h-auto max-w-full truncate rounded-sm p-0 text-left text-sm font-normal hover:bg-transparent hover:text-foreground/80 disabled:cursor-default disabled:opacity-100"
                    title={
                      threadState.thread
                        ? t("Rename session")
                        : agentSessionTitle
                    }
                    onClick={startTitleEdit}
                  >
                    {agentSessionTitle}
                  </Button>
                </h2>
              )}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <Button
                variant="ghost"
                size="sm"
                className="h-7 gap-1.5 rounded-md px-[7px] text-[13px] text-muted-foreground aria-expanded:bg-selection aria-expanded:text-selection-foreground"
                aria-expanded={sidebarOpen && sidebarTab === "state"}
                aria-controls={sidebarOpen ? "chat-workspace-panel" : undefined}
                onClick={() => togglePanel("state")}
              >
                <Gauge className="size-4" />
                <span className="@max-[420px]/workspace:sr-only">{t("Status")}</span>
              </Button>
              <Button
                variant="ghost"
                size="icon"
                type="button"
                className="size-7 text-muted-foreground"
                aria-label={t("Open workspace")}
                title={t("Open workspace")}
                aria-expanded={sidebarOpen && sidebarTab === "files"}
                aria-controls={sidebarOpen ? "chat-workspace-panel" : undefined}
                onClick={() => togglePanel("files")}
              >
                <PanelRight />
              </Button>
            </div>
          </header>
        ) : null}
        <div
          ref={scroller}
          className={cn("min-h-0 flex-1 overflow-y-auto overscroll-contain", stateMargin)}
          onScroll={(event) => {
            const element = event.currentTarget;
            follow.current = element.scrollHeight - element.scrollTop - element.clientHeight <= 48;
            setShowScroll(!follow.current);
          }}
        >
          <div className={`mx-auto grid w-full max-w-[800px] grid-cols-1 content-start py-4 ${embedded ? "gap-4 px-4" : "gap-6 px-4 md:px-8"}`}>
            {loading ? (
              <Thinking label="Loading session" />
            ) : (
              <>
                {threadState.nextBeforeMessageId !== null && (
                  <div className="flex justify-center">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={threadState.loadingEarlier}
                      onClick={() => void handleLoadEarlier()}
                    >
                      {threadState.loadingEarlier ? t("Loading more...") : t("Load more")}
                    </Button>
                  </div>
                )}
                <AgentSessionMessages
                  inspections={history.runs}
                  messages={threadState.messages}
                  threadId={threadState.thread?.thread_id}
                  currentRunId={runState.runId}
                  status={runState.runStatus}
                  active={active}
                  waiting={Boolean(pending)}
                  startedAt={runState.startedAt}
                />
              </>
            )}
          </div>
        </div>

        <footer
          className={cn(
            "inset-x-0",
            docked
              ? "relative flex shrink-0 flex-col bg-card"
              : "absolute top-[45%] mx-auto w-[90%] max-w-[800px] -translate-y-1/2 px-0",
            (pending || (!embedded && cooperation.questions.length > 0)) && "max-h-full",
            stateMargin,
          )}
        >
          {docked && showScroll && (
            <Button
              variant="ghost"
              size="icon"
              type="button"
              aria-label={t("Scroll to latest message")}
              title={t("Scroll to latest message")}
              className="absolute -top-12 left-1/2 z-10 size-9 -translate-x-1/2 rounded-full border border-border bg-card text-muted-foreground shadow-sm hover:bg-muted"
              onClick={() => {
                follow.current = true;
                scroller.current?.scrollTo({
                  top: scroller.current.scrollHeight,
                  behavior: "smooth",
                });
                setShowScroll(false);
              }}
            >
              <ArrowDown size={17} />
            </Button>
          )}
          <div
            className={`${docked ? "px-3.5 pt-3.5 pb-[max(1rem,env(safe-area-inset-bottom))]" : ""} ${pending || (!embedded && cooperation.questions.length) ? "min-h-0 overflow-y-auto overscroll-contain" : ""}`}
          >
            <div className="relative mx-auto grid w-full min-w-0 max-w-[800px] grid-cols-1 gap-2">
              {!docked && !loading && (
                <div className="mb-[clamp(12px,7dvh,84px)] py-2.5 text-center select-none">
                  <h1 className="text-[1.4rem] leading-snug font-semibold">
                    {t("Welcome to AM")}
                  </h1>
                </div>
              )}
              {!threadId && catalogError && (
                <div role="alert" className="flex items-center justify-between gap-2 rounded-md bg-destructive-muted px-3 py-1 text-sm text-destructive">
                  {catalogError}
                  <Button variant="link" size="sm" onClick={() => setCatalogRevision((value) => value + 1)}>
                    {t("Retry")}
                  </Button>
                </div>
              )}
              {displayedError && (
                <div
                  role="alert"
                  className="flex items-start justify-between gap-2 rounded-md bg-destructive-muted px-3 py-2 text-sm text-destructive"
                >
                  <div className="min-w-0 flex-1">
                    <span>{displayedError}</span>
                    {threadId && !loadedId && !loading && (
                      <Button variant="link" size="sm" onClick={() => void loadThread(threadId)}>{t("Retry")}</Button>
                    )}
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    aria-label={t("Close")}
                    className="shrink-0 text-destructive hover:bg-destructive/10 hover:text-destructive"
                    onClick={dismissError}
                  >
                    <X className="size-3.5" aria-hidden="true" />
                  </Button>
                </div>
              )}
              {!embedded && cooperation.currentId && (
                <CooperationQuestions key={cooperation.currentId} tree={cooperation} showQuestion={!pending}
                  onOpen={(id) => {
                    setSidebarOpen(false);
                    cooperation.open(id);
                  }} />
              )}
              {!loading && pending && connected && (
                <AskUser
                  key={pending.created_by_run_id}
                  interaction={pending}
                  actor={session?.path ?? threadState.thread?.agent_id}
                  initiallyOpen={focused && (embedded || !cooperation.visible)}
                  disabled={runState.resuming}
                  submit={(answers) => void submitResume(answers)}
                />
              )}
              {runState.queuedRequests.length > 0 && (
                <QueuedRequestList
                  requests={runState.queuedRequests}
                  queueState={runState.queueState}
                  isActive={active}
                  canSteerActiveRun={canSteerActiveRun}
                  hasPendingInteraction={Boolean(pending)}
                  isSubmitting={submitting}
                  steeringRequestId={steeringRequestId}
                  isContinuing={runState.continuingQueue}
                  onSteer={(requestId) => void steerQueuedRequest(requestId)}
                  onContinue={() => void handleContinueQueue()}
                  onRemove={(requestId) => void removeQueuedRequest(requestId)}
                />
              )}
              <div className="min-w-0">
                {!embedded && !threadId && (
                  <div className="mx-3 -mb-0.5 flex min-h-9 items-start gap-1 rounded-t-2xl bg-muted px-3.5 pt-1 pb-0.5">
                    <NewChatProject projectId={projectId} disabled={submitting} />
                    <NewChatKnowledge disabled={submitting} selected={knowledgeBaseIds} setSelected={setKnowledgeBaseIds} />
                  </div>
                )}
                <AgentMessageComposer
                  contextUsage={showUsage && (
                    <ContextUsageRing usage={usage} open={sidebarOpen && sidebarTab === "state"} onToggle={() => togglePanel("state")} />
                  )}
                  agents={threadId ? undefined : entryAgents}
                  selectAgent={props.embedded ? undefined : props.onSelectAgent}
                  sendDisabled={!threadId && !entryAgentId}
                  messageLabel={session ? t("Message {{name}}", { name: session.name }) : undefined}
                  draft={draft}
                  setDraft={setDraft}
                  attachments={attachmentState.attachments}
                  uploading={attachmentState.uploadingCount}
                  running={active}
                  canSteer={canSteerActiveRun && !hasPendingSteer && !steeringRequestId && !pending}
                  disabled={inputDisabled}
                  modelId={selectedModelId}
                  models={models}
                  modelsLoading={modelsLoading}
                  placement={docked ? "top" : "bottom"}
                  projectId={projectId}
                  threadId={threadState.thread?.thread_id}
                  agentId={threadState.thread?.agent_id ?? entryAgentId}
                  selectModel={selectModel}
                  toolApprovalMode={toolApprovalMode}
                  selectToolApproval={(value) => setTrustedThread(value === "always_trust" ? threadId ?? "" : null)}
                  upload={(files) => {
                    setErrorState("");
                    void attachments.uploadFiles(files);
                  }}
                  removeAttachment={attachments.removeAttachment}
                  submit={(policy) => void submit(policy)}
                  cancel={() => void cancel()}
                />
              </div>
            </div>
          </div>
        </footer>
      </div>

      {!embedded && <ChatWorkspaceSidebar
        open={sidebarOpen && Boolean(threadId)}
        contextUsage={showUsage && (
          <ContextUsagePanel key={loadedId} usage={usage} history={history} hasEarlier={threadState.nextBeforeMessageId !== null} />
        )}
        cooperation={cooperation}
        tab={sidebarTab}
        onTabChange={setSidebarTab}
        onClose={() => setSidebarOpen(false)}
        threadId={threadState.thread?.thread_id}
        agentId={threadState.thread?.agent_id ?? entryAgentId}
        modelId={selectedModelId}
        runId={runState.runId}
        runStatus={runState.runStatus}
        statusLabel={statusLabel}
        statusDotClass={statusDotClass}
        active={active}
        messages={threadState.messages}
      />}
    </>
  );
}
