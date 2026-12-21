import { Button } from "@/components/ui/button";
import { useEffect, useEffectEvent, useRef, useState } from "react";
import { ArrowDown, PanelRight } from "lucide-react";
import { useLocation, useNavigate, useParams, useSearchParams } from "react-router";

import {
  checkThreadWorkdir,
  createThread,
  generateThreadTitle,
  getThreadDetail,
  listChatAgents,
  renameThread,
  type QueuedRunRequestItem,
} from "@/api/thread";
import { ApiError } from "@/api/client";
import type { UploadedAttachmentResponse } from "@/api/attachment";
import { Input } from "@/components/ui/input";
import {
  consumeAgentRunRequestStream,
  getAgentRunRequest,
  getThreadQueueSnapshot,
  type AgentRunEndEvent,
} from "@/api/agent-run";
import { AskUser } from "@/pages/chat/components/AskUser";
import { AgentMessageComposer } from "@/pages/chat/components/AgentMessageComposer";
import { QueuedRequestList } from "@/pages/chat/components/QueuedRequestList";
import {
  ChatWorkspaceSidebar,
  type ChatSidebarTab,
} from "@/pages/chat/components/ChatWorkspaceSidebar";
import { AgentSessionMessages } from "@/pages/chat/components/AgentSessionMessages";
import { Thinking } from "@/pages/chat/components/Thinking";
import { useAgentRun } from "@/pages/chat/hooks/useAgentRun";
import { useAttachments } from "@/pages/chat/hooks/useAttachments";
import { useThread } from "@/pages/chat/hooks/useThread";
import { useModel } from "@/context/ModelContext";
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
const REQUEST_SSE_TERMINAL_EVENTS = new Set([
  "run_created",
  "failed",
  "cancelled",
  "rejected",
  "error",
]);

/** 可被 AbortSignal 立即中断的退避等待，避免切换会话或卸载后泄漏定时器。 */
function waitWithAbort(ms: number, signal: AbortSignal): Promise<boolean> {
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

interface ChatSubmission {
  query: string;
  draft: string;
  attachments: UploadedAttachmentResponse[];
  optimisticMessageId: number;
}

/** 编排当前会话的消息展示、用户发送、Run 订阅及提问恢复。 */
export default function ChatPage() {
  const { t } = useTranslation();
  /** 提取可展示的异常消息，未知异常使用统一提示。 */
  const errorText = (caught: unknown) =>
    caught instanceof Error ? caught.message : t("Request failed");
  const { threadId } = useParams();
  const [search] = useSearchParams();
  const location = useLocation();
  const projectId = threadId ? undefined : search.get("project") || undefined;
  const creation = useRef<{ intent: string; key: string } | null>(null);
  const navigate = useNavigate();
  const {
    models,
    selectedModelId,
    loading: modelsLoading,
    selectModel,
  } = useModel();
  const thread = useThread();
  const attachments = useAttachments(errorText);
  const run = useAgentRun();
  const scroller = useRef<HTMLDivElement>(null);
  const controller = useRef<AbortController | null>(null);
  const requestStreams = useRef<Map<string, AbortController>>(new Map());
  const requestStreamThread = useRef<string | null>(null);
  const operation = useRef(0);
  const threadVersion = useRef(0);
  const submissionInFlight = useRef(false);
  const steeringInFlight = useRef<string | null>(null);
  const [workdirError, setWorkdirError] = useState("");
  const [checkRevision, setCheckRevision] = useState(0);
  useEffect(() => {
    let active = true;
    setWorkdirError("");
    if (threadId) {
      void checkThreadWorkdir(threadId).catch((cause: unknown) => {
        if (active && cause instanceof ApiError && cause.status === 409) setWorkdirError(cause.message);
      });
    }
    return () => { active = false };
  }, [threadId, checkRevision]);

  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [steeringRequestId, setSteeringRequestId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [showScroll, setShowScroll] = useState(false);
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [sidebarTab, setSidebarTab] = useState<ChatSidebarTab>("files");

  const [entryAgentId, setEntryAgentId] = useState<string>();

  // 首次输入时的 Skill 清单和首次提交使用同一个公开 Agent。
  useEffect(() => {
    if (threadId) return;
    let current = true;
    async function loadEntryAgent() {
      try {
        const agents = await listChatAgents();
        if (current) setEntryAgentId(agents[0]?.id);
      } catch {
        // 预加载失败时在提交阶段重试，由发送流程展示错误。
        if (current) setEntryAgentId(undefined);
      }
    }
    void loadEntryAgent();
    return () => { current = false; };
  }, [threadId]);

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
        void refreshAndMonitorThread(id);
      }
    };

    const handleTerminalStatus = (errorMessage?: string | null) => {
      streamController.abort();
      requestStreams.current.delete(requestId);
      if (errorMessage !== undefined) {
        setError(errorMessage || t("Queued request failed"));
      }
      void syncQueuedRequests(id, operation.current).then((snapshot) => {
        if (snapshot?.queue.status === "running" && !run.isActive()) {
          void refreshAndMonitorThread(id);
        }
      });
    };

    try {
      while (isCurrent()) {
        let terminalHandled = false;
        let firstEventAt: number | null = null;
        try {
          const lastEvent = await consumeAgentRunRequestStream(
            requestId,
            streamController.signal,
            async (reqEvent) => {
              if (!isCurrent()) return;
              firstEventAt ??= Date.now();
              if (reqEvent.event === "queued") return;
              if (reqEvent.event === "run_created") {
                terminalHandled = true;
                handOverDispatchedRun(reqEvent.run_id ?? null);
              } else if (reqEvent.event === "failed") {
                terminalHandled = true;
                handleTerminalStatus(reqEvent.error ?? null);
              } else if (
                reqEvent.event === "cancelled" ||
                reqEvent.event === "rejected" ||
                reqEvent.event === "error"
              ) {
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
          console.warn("Request SSE error:", caught);
        }

        // 每条新连接都会收到初始 queued；仅在连接稳定存活后重置退避，避免快速断流时始终按 1 秒重试。
        if (
          firstEventAt !== null &&
          Date.now() - firstEventAt >= REQUEST_SSE_STABLE_MS
        ) {
          attempt = 0;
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
            requestId,
            streamController.signal,
          );
          if (!isCurrent()) return;
          if (latest.status === "dispatched") {
            handOverDispatchedRun(latest.run_id);
            return;
          }
          if (latest.status !== "queued") {
            handleTerminalStatus(latest.status === "failed" ? latest.error : undefined);
            return;
          }
        } catch (statusError) {
          if (isAbortError(statusError) || !isCurrent()) return;
          if (statusError instanceof ApiError && statusError.status === 404) {
            handleTerminalStatus();
            return;
          }
          console.warn("Request status check error:", statusError);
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

  /** 中断当前页面的事件订阅并释放控制器引用。 */
  const abortStream = () => {
    controller.current?.abort();
    controller.current = null;
  };
  /** 使旧会话及附件上传的在途操作失效，重置流合并状态并断开旧订阅。 */
  const invalidate = () => {
    operation.current++;
    threadVersion.current++;
    attachments.invalidate();
    thread.resetStream();
    abortStream();
    abortRequestStreams();
  };

  /** 加载会话和持久化消息；仅在操作版本仍匹配时更新页面，并返回活动 Run。 */
  async function loadThreadDetail(id: string, expected: number) {
    const detail = await getThreadDetail(id);
    if (operation.current !== expected) return null;
    thread.setThread(detail.thread);
    thread.setMessages(detail.messages);
    const activeRun = run.restoreRunFromThread(detail);
    subscribeQueuedRequests(id, detail.queued_requests ?? []);
    return activeRun;
  }

  /**
   * 持续订阅指定会话的当前 Run，将流事件交给 useThread 合并到消息列表。
   * 断流后读取会话状态，仍在运行则间隔一秒重连；终态后重新加载持久化消息。
   */
  async function monitorRun(id: string, expected: number) {
    let monitoredRunId = run.getState().runId ?? "";
    if (!monitoredRunId || !run.getState().streamUrl || !run.isActive()) return;

    while (
      operation.current === expected &&
      run.getState().runId === monitoredRunId &&
      run.getState().streamUrl &&
      run.isActive()
    ) {
      thread.resetStream(id);
      thread.clearRunStreamMessages(monitoredRunId);
      const activeController = new AbortController();
      controller.current = activeController;
      let endEvent: AgentRunEndEvent;
      try {
        const consumed = await run.consumeRunStream(
          activeController.signal,
          (event) => {
            if (
              operation.current === expected &&
              run.getState().runId === monitoredRunId
            ) {
              thread.applyRunMessageEvent(event, monitoredRunId);
            }
          },
        );
        if (!consumed) return;
        thread.flushRunStream(monitoredRunId);
        endEvent = consumed;
      } catch (caught) {
        if (operation.current !== expected || isAbortError(caught)) return;
        thread.flushRunStream(monitoredRunId);
        setError(errorText(caught));
        try {
          await loadThreadDetail(id, expected);
        } catch {
          // 会话详情读取失败时保留已知 Run 状态，继续尝试订阅。
        }
        if (operation.current !== expected) return;
        if (run.isActive() && run.getState().runId !== monitoredRunId) {
          monitoredRunId = run.getState().runId ?? "";
          continue;
        }
        if (!run.isActive()) {
          setError(
            run.getState().runStatus === "failed"
              ? t("Agent execution failed")
              : "",
          );
          return;
        }
        await new Promise((resolve) => window.setTimeout(resolve, 1000));
        continue;
      } finally {
        if (controller.current === activeController) controller.current = null;
      }

      if (operation.current !== expected) return;
      setError("");
      try {
        await loadThreadDetail(id, expected);
      } catch (caught) {
        if (operation.current === expected && !isAbortError(caught)) {
          setError(errorText(caught));
        }
      }
      if (operation.current !== expected) return;
      if (run.isActive() && run.getState().runId !== monitoredRunId) {
        monitoredRunId = run.getState().runId ?? "";
        continue;
      }

      if (endEvent.status === "failed") {
        setError(endEvent.error || t("Agent execution failed"));
      }
      return;
    }
  }

  /** 切换到指定会话，重置本地输入和 Run 状态，加载详情后接续已有活动 Run。 */
  async function loadThread(id: string) {
    const expected = ++operation.current;
    threadVersion.current++;
    attachments.reset();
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
  const boundModelSpec = thread.state.thread?.metadata.model_spec;
  useEffect(() => {
    if (typeof boundModelSpec === "string" && boundModelSpec) selectModel(boundModelSpec);
  }, [boundModelSpec, thread.state.thread?.thread_id, selectModel]);
  useEffect(() => {
    creation.current = null;
    onRouteChange(threadId);
  }, [threadId, projectId]);

  useEffect(() => () => onUnmount(), []);
  useEffect(() => {
    const element = scroller.current;
    if (element) {
      element.scrollTo({ top: element.scrollHeight, behavior: "auto" });
      setShowScroll(false);
    }
  }, [thread.state.messages, run.state.pendingInteraction]);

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
      });
      if (threadVersion.current !== submittedThreadVersion) return false;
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
   * 运行中无论是 enqueue 还是 steer 均立即发送 POST /api/agent/runs 持久化到数据库等待区。
   */
  async function submit(dispatchPolicy: "enqueue" | "steer" = "enqueue") {
    if (run.getState().pendingInteraction) return;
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
        const agentId = entryAgentId ?? (await listChatAgents())[0]?.id;
        if (operation.current !== expected) return;
        if (!agentId) throw new Error(t("No agent is available for chat"));
        const namingText = projectId ? "" : submission.query.slice(0, 256);
        const intent = JSON.stringify([agentId, selectedModelId, projectId, namingText]);
        if (creation.current?.intent !== intent) {
          creation.current = { intent, key: crypto.randomUUID() };
        }
        const created = await createThread(agentId, selectedModelId || undefined, projectId, namingText, creation.current.key);
        if (operation.current !== expected) return;
        currentThread = created;
        thread.setThread(currentThread);
        if (threadId !== created.thread_id) {
          navigate(`/c/${encodeURIComponent(created.thread_id)}`, {
            replace: true,
          });
        }
      }
      if (operation.current !== expected) return;
      const createdRun = await run.createRun({
        query: submission.query,
        agentId: currentThread.agent_id,
        threadId: currentThread.thread_id,
        attachmentFileIds: submission.attachments.map((item) => item.file_id),
        modelSpec: selectedModelId || undefined,
      });
      if (operation.current !== expected) return;
      runCreated = true;
      if (isFirstMessage && submission.query) {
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
      await run.cancelQueuedRequest(requestId);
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
      await run.steerQueuedRequest(requestId);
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
      await run.cancelCurrentRun();
    } catch (caught) {
      setError(errorText(caught));
    }
  }

  /**
   * 将提问组件提交的 question_id → 选项 value 字典放入 request_metadata.resume。
   * 携带当前会话和 Agent、type=resume 及新请求 ID，成功后订阅新的 Resume Run。
   */
  async function submitResume(answers: Record<string, string>) {
    const interaction = run.getState().pendingInteraction;
    const currentThread = thread.getState().thread;
    if (!interaction || !currentThread || run.getState().resuming) return;
    const expected = ++operation.current;
    abortStream();
    setError("");
    try {
      await run.resumeRun(interaction.created_by_run_id, {
        agent_id: currentThread.agent_id,
        thread_id: currentThread.thread_id,
        request_metadata: {
          type: "resume",
          request_id: crypto.randomUUID(),
          resume: { answers },
        },
      });
      if (operation.current === expected) {
        await monitorRun(currentThread.thread_id, expected);
      }
    } catch (caught) {
      if (operation.current === expected && !isAbortError(caught)) {
        setError(errorText(caught));
      }
    }
  }

  const threadState = thread.state;
  const attachmentState = attachments.state;
  const runState = run.state;
  const active = run.isActive();
  const canSteerActiveRun = run.isSteerable();
  const hasPendingSteer = runState.queuedRequests.some(
    (item) => item.dispatch_policy === "steer",
  );
  const pending = runState.pendingInteraction;
  const inputDisabled =
    Boolean(workdirError) ||
    loading ||
    runState.cancelling ||
    runState.resuming ||
    Boolean(pending) ||
    submitting;
  const docked = threadState.messages.length > 0 || Boolean(pending);
  const displayedError = attachmentState.uploadError || (workdirError ? "" : error);
  const agentSessionTitle =
    threadState.thread?.title ||
    (threadId ? t("Untitled Session") : t("New chat"));
  const statusLabel = active
    ? t("In progress")
    : pending
      ? t("Interrupted")
      : runState.runStatus === "failed" || Boolean(displayedError)
        ? t("Failed")
        : runState.runStatus === "cancelled"
          ? t("Cancelled")
          : t("Active");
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
    <section className="relative flex h-full min-h-0 flex-row bg-card text-foreground">
      <div className="relative flex h-full min-h-0 min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center justify-between gap-3 border-b border-border bg-card px-(--page-padding)">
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
                aria-label={t("Session title")}
                className="h-7 w-[min(42vw,360px)] text-sm"
              />
            ) : (
              <h2 className="min-w-0 truncate text-sm font-medium">
                <Button
                  type="button"
                  variant="ghost"
                  className="h-auto max-w-full truncate rounded-sm p-0 text-left text-sm font-medium hover:bg-transparent hover:text-foreground/80"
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
          <div className="flex shrink-0 items-center gap-1">
            <Button
              variant="ghost"
              size="icon-sm"
              type="button"
              aria-label={t("Open workspace")}
              title={t("Open workspace")}
              aria-expanded={sidebarOpen}
              onClick={() => setSidebarOpen((current) => !current)}
            >
              <PanelRight />
            </Button>
          </div>
        </header>
        <div
          ref={scroller}
          className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
          onScroll={(event) => {
            const element = event.currentTarget;
            setShowScroll(
              element.scrollHeight - element.scrollTop - element.clientHeight >
              48,
            );
          }}
        >
          <div className="mx-auto grid w-full max-w-[800px] content-start gap-6 px-8 py-4">
            {loading ? (
              <Thinking label="Loading session" />
            ) : (
              <AgentSessionMessages
                messages={threadState.messages}
                threadId={threadState.thread?.thread_id}
                currentRunId={runState.runId}
                status={runState.runStatus}
                active={active}
                waiting={Boolean(pending)}
                startedAt={runState.startedAt}
              />
            )}
          </div>
        </div>

        <footer
          className={`inset-x-0 ${docked
              ? "shrink-0 bg-card px-3.5 pt-3.5 pb-[max(1rem,env(safe-area-inset-bottom))]"
              : "absolute top-[45%] mx-auto w-[90%] max-w-[800px] -translate-y-1/2 px-0"
            } ${pending ? "max-h-full overflow-y-auto overscroll-contain" : ""}`}
        >
          <div className="relative mx-auto grid w-full max-w-[800px] gap-2">
            {!docked && !loading && (
              <div className="mb-4 text-center select-none">
                <h1 className="text-2xl font-semibold">
                  {t("Welcome to AM")}
                </h1>
              </div>
            )}
            {workdirError && (
              <div role="alert" className="flex items-center justify-between gap-2 rounded-md bg-destructive-muted px-3 py-2 text-sm text-destructive">
                <span>{workdirError}</span>
                <Button variant="outline" size="sm" onClick={() => setCheckRevision((current) => current + 1)}>{t("Retry")}</Button>
              </div>
            )}
            {displayedError && (
              <p
                role="alert"
                className="m-0 rounded-md bg-destructive-muted px-3 py-2 text-sm text-destructive"
              >
                {displayedError}
              </p>
            )}
            {docked && showScroll && (
              <Button
                variant="ghost"
                type="button"
                aria-label={t("Scroll to latest message")}
                title={t("Scroll to latest message")}
                className="z-10 grid size-9 place-items-center justify-self-center rounded-full border border-border bg-card text-muted-foreground"
                onClick={() => {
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
            {!loading && pending && (
              <AskUser
                key={pending.created_by_run_id}
                interaction={pending}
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
            {projectId && !threadState.thread && (
              <p className="mb-2 truncate text-sm text-muted-foreground">
                {t("New chat in {{project}}", { project: location.state?.projectName || t("Project") })}
              </p>
            )}
            <AgentMessageComposer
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
              threadId={threadState.thread?.thread_id}
              agentId={threadState.thread?.agent_id ?? entryAgentId}
              selectModel={selectModel}
              upload={(files) => void attachments.uploadFiles(files)}
              removeAttachment={attachments.removeAttachment}
              submit={(policy) => void submit(policy)}
              cancel={() => void cancel()}
            />
          </div>
        </footer>
      </div>

      <ChatWorkspaceSidebar
        key={threadState.thread?.thread_id}
        open={sidebarOpen}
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
      />
    </section>
  );
}
