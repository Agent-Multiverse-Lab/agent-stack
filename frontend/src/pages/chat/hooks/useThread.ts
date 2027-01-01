import { useCallback, useEffect, useRef, useState } from "react";

import {
  useStreamSmoother,
  type StreamTextChunk,
} from "@/pages/chat/hooks/useStreamSmoother";
import type { AgentRunStreamEvent } from "@/api/agent-run";
import { isAgentRunEndType } from "@/api/agent-session-events";
import {
  getThreadDetail,
  type ThreadMessageResponse,
  type ThreadMetadataResponse,
} from "@/api/thread";
import type { ChatMessage } from "@/pages/chat/types";

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null;

const asWireString = (value: unknown) => {
  if (typeof value !== "string") return undefined;
  const normalized = value.trim();
  return normalized && !["None", "null", "undefined"].includes(normalized)
    ? normalized
    : undefined;
};

const hasToolErrorStatus = (value: unknown): boolean => {
  if (Array.isArray(value)) return value.some(hasToolErrorStatus);
  if (!isRecord(value)) return false;
  if (value.status === "error") return true;
  return hasToolErrorStatus(value.update) || hasToolErrorStatus(value.messages);
};

interface ToolCallIdentity {
  toolCallId: string;
  messageId?: string;
  index?: number;
}

interface ToolActivity {
  id: string;
  messageId?: string;
  index?: number;
  hidden?: boolean;
  settled?: boolean;
}

type RunToolActivities = Map<string, ToolActivity[]>;

function resolveToolActivity(
  activities: RunToolActivities,
  event: AgentRunStreamEvent,
  identity: ToolCallIdentity,
) {
  const key = JSON.stringify([event.run_id, event.thread_id, event.namespace ?? [], identity.toolCallId]);
  const calls = activities.get(key) ?? [];
  // 执行事件没有模型消息 ID，跟随最近一次声明。旧声明重放不改变当前调用。
  let activity = calls.at(-1);
  if (identity.messageId) {
    const replay = calls.find(call => call.messageId === identity.messageId && call.index === identity.index);
    if (replay) return replay;
    // 先到的 start 可以补上声明。恢复段已结束的工具则保留自己的卡片。
    if (activity?.messageId || activity?.settled) activity = undefined;
  } else if (activity?.settled && event.type === "agent.session.turn.tool.started") {
    // 无声明的恢复执行也可能复用上一张卡片的编号。
    activity = undefined;
  }
  if (!activity) {
    activity = { id: `${key}:${calls.length}` };
    calls.push(activity);
    activities.set(key, calls);
  }
  if (identity.messageId) {
    activity.messageId = identity.messageId;
    activity.index = identity.index;
  }
  return activity;
}

const toChatMessage = (message: ThreadMessageResponse): ChatMessage => ({
  type: message.role === "user" ? "human" : "ai",
  payload: { type: "text", event: message },
});

export const toChatMessages = (message: ThreadMessageResponse): ChatMessage[] => {
  if (message.role === "user") return [toChatMessage(message)];
  const messages: ChatMessage[] = [];
  const process = (event: Record<string, unknown>) => messages.push({
    type: "ai",
    payload: { type: "tool", event: { ...message, ...event } },
  });
  if (message.reasoning_content) {
    process({ type: "reasoning", content: message.reasoning_content });
  }
  if (message.message_type === "agent_state") {
    if (message.agent_state?.agent_todo.length) {
      process({ name: "agent_state", agent_state: message.agent_state });
    }
    return messages;
  }
  if (
    message.role !== "tool" &&
    (message.content.trim() || (message.attachments && message.attachments.length > 0))
  ) {
    messages.push(toChatMessage(message));
  }
  for (const tool of message.tool_calls ?? []) {
    if (tool.name === "ask_user") continue;
    process({ ...tool, type: "tool_call", activity_id: JSON.stringify([message.message_id, tool.tool_call_id]) });
  }
  // 仅产生工具调用的模型记录也可能有独立用量和耗时。
  if (!messages.length && message.run && (message.is_model_operation || message.message_type === "tool_audit")) {
    messages.push({ type: "ai", payload: { type: "audit", event: message } });
  }
  return messages;
};

const chatMessageEvent = (message: ChatMessage) =>
  isRecord(message.payload.event) ? message.payload.event : null;

const chatMessageId = (message: ChatMessage) =>
  chatMessageEvent(message)?.message_id;

const chatMessageRunId = (message: ChatMessage) => {
  const event = chatMessageEvent(message);
  if (typeof event?.run_id === "string") return event.run_id;
  if (!isRecord(event?.run) || typeof event.run.run_id !== "string")
    return null;
  return event.run.run_id;
};

const hasAgentTodo = (event: AgentRunStreamEvent) => {
  if (!isRecord(event.agent_state)) return false;
  const todos = event.agent_state.agent_todo;
  return (
    Array.isArray(todos) &&
    todos.some(
      (todo) =>
        isRecord(todo) &&
        typeof todo.content === "string" &&
        todo.content.trim().length > 0 &&
        ["pending", "in_progress", "completed"].includes(String(todo.status)),
    )
  );
};

interface ThreadState {
  thread: ThreadMetadataResponse | null;
  messages: ChatMessage[];
  nextBeforeMessageId: number | string | null;
  loadingEarlier: boolean;
}

type ThreadStateUpdater = (previous: ThreadState) => ThreadState;

const initialThreadState = (): ThreadState => ({
  thread: null,
  messages: [],
  nextBeforeMessageId: null,
  loadingEarlier: false,
});

/** Owns the backend Thread and its persisted and streamed messages. */
export function useThread() {
  const [state, setState] = useState<ThreadState>(initialThreadState);
  const current = useRef(state);
  const nextOptimisticId = useRef(-1);
  const toolActivities = useRef(new Map<string, RunToolActivities>());
  const replay = useRef<{ runId: string; hasOutput: boolean } | null>(null);
  const earlierRequest = useRef<AbortController | null>(null);
  const paginationGeneration = useRef(0);

  useEffect(
    () => () => {
      earlierRequest.current?.abort();
      earlierRequest.current = null;
    },
    [],
  );

  // Async stream callbacks must always read the latest AgentSession snapshot.
  const getState = useCallback(() => current.current, []);
  const update = useCallback(
    (updater: ThreadStateUpdater) => {
      const next = updater(current.current);
      current.current = next;
      setState(next);
    },
    [],
  );
  const getMessages = useCallback(() => current.current.messages, []);
  const updateMessages = useCallback(
    (change: ChatMessage[] | ((previous: ChatMessage[]) => ChatMessage[])) => {
      update((previous) => {
        let messages = typeof change === "function" ? change(previous.messages) : change;
        const run = replay.current;
        // 首条流消息前仍可翻页读取历史，避免连接失败时丢掉旧页。流和历史的消息 ID 不通用。
        if (run && !run.hasOutput && messages.some(
          (item) => item.type === "ai" && chatMessageEvent(item)?.run_id === run.runId,
        )) {
          run.hasOutput = true;
          messages = messages.filter((item) => {
            const historyRun = chatMessageEvent(item)?.run;
            return item.type !== "ai" || !isRecord(historyRun) || historyRun.run_id !== run.runId;
          });
        }
        return { ...previous, messages };
      });
    },
    [update],
  );

  function addOptimisticMessage(message: Omit<ThreadMessageResponse, "message_id">) {
    const messageId = nextOptimisticId.current--;
    updateMessages((previous) => [
      ...previous,
      toChatMessage({ ...message, message_id: messageId }),
    ]);
    return messageId;
  }

  function removeOptimisticMessage(messageId: number) {
    updateMessages((previous) => previous.filter(
      (message) => chatMessageId(message) !== messageId,
    ));
  }

  function clearRunStreamMessages(runId: string) {
    streamSmoother.resetRun(runId);
    toolActivities.current.delete(runId);
    replay.current = { runId, hasOutput: false };
    updateMessages((messages) =>
      // 从 Stream 起点重放当前 Run，先移除它的历史投影，避免与重放内容重复。
      messages.filter((message) => message.type !== "ai" || chatMessageRunId(message) !== runId),
    );
  }

  const appendAiText = useCallback(
    (chunks: StreamTextChunk[], replace = false) => {
      if (!chunks.length) return;
      updateMessages((previous) => {
        const messages = [...previous];
        for (const chunk of chunks) {
          const index = messages.findIndex(
            (message) =>
              message.type === "ai" &&
              message.payload.type === "text" &&
              chatMessageId(message) === chunk.messageId &&
              chatMessageRunId(message) === chunk.runId &&
              chatMessageEvent(message)?.thread_id === chunk.threadId,
          );
          if (index === -1) {
            messages.push({
              type: "ai",
              payload: {
                type: "text",
                event: {
                  message_id: chunk.messageId,
                  thread_id: chunk.threadId,
                  run_id: chunk.runId,
                  content: chunk.content,
                  status: "streaming",
                  attachments: [],
                  created_at: chunk.createdAt,
                },
              },
            });
            continue;
          }
          const message = messages[index];
          const currentEvent = chatMessageEvent(message);
          if (!currentEvent) continue;
          const content =
            typeof currentEvent.content === "string" ? currentEvent.content : "";
          messages[index] = {
            ...message,
            payload: {
              ...message.payload,
              event: {
                ...currentEvent,
                content: replace ? chunk.content : content + chunk.content,
              },
            },
          };
        }
        return messages;
      });
    },
    [updateMessages],
  );
  const streamSmoother = useStreamSmoother(appendAiText);

  function appendReasoning(
    event: AgentRunStreamEvent,
    messageId: string,
    threadId: string | null,
    content: string,
  ) {
    updateMessages((previous) => {
      const messages = [...previous];
      const index = messages.findIndex((message) => {
        const item = chatMessageEvent(message);
        return message.type === "ai" && message.payload.type === "tool" &&
          item?.type === "reasoning" && item.message_id === messageId &&
          item.run_id === event.run_id && item.thread_id === threadId;
      });
      const currentEvent = index === -1 ? null : chatMessageEvent(messages[index]);
      const message: ChatMessage = {
        type: "ai",
        payload: {
          type: "tool",
          event: {
            type: "reasoning",
            message_id: messageId,
            run_id: event.run_id,
            thread_id: threadId,
            created_at: currentEvent?.created_at ?? event.created_at,
            content: String(currentEvent?.content ?? "") + content,
          },
        },
      };
      if (index === -1) messages.push(message);
      else messages[index] = message;
      return messages;
    });
  }

  function upsertToolCall(
    event: AgentRunStreamEvent,
    threadId: string | null,
    identity: ToolCallIdentity,
    patch: Record<string, unknown>,
  ) {
    streamSmoother.flushThread(threadId);
    const activities = toolActivities.current.get(event.run_id) ?? new Map<string, ToolActivity[]>();
    toolActivities.current.set(event.run_id, activities);
    const activity = resolveToolActivity(activities, event, identity);
    if (patch.status === "completed" || patch.status === "error") activity.settled = true;
    if (patch.name === "ask_user") activity.hidden = true;
    const matchesToolCall = (message: ChatMessage) => chatMessageEvent(message)?.activity_id === activity.id;
    if (activity.hidden) {
      const messages = getMessages();
      const remaining = messages.filter((message) => !matchesToolCall(message));
      if (remaining.length !== messages.length) updateMessages(remaining);
      return;
    }
    updateMessages((previous) => {
      const messages = [...previous];
      const index = messages.findIndex(matchesToolCall);
      const currentEvent = index === -1 ? null : chatMessageEvent(messages[index]);
      const nextEvent: Record<string, unknown> = {
        ...currentEvent,
        ...patch,
        type: "tool_call",
        activity_id: activity.id,
        tool_call_id: identity.toolCallId,
        message_id: activity.messageId,
        index: activity.index,
        run_id: event.run_id,
        thread_id: threadId,
        created_at: currentEvent?.created_at ?? event.created_at,
        status: patch.status ?? currentEvent?.status ?? "pending",
      };
      if (Array.isArray(patch.output_deltas)) {
        nextEvent.output_deltas = [
          ...(Array.isArray(currentEvent?.output_deltas) ? currentEvent.output_deltas : []),
          ...patch.output_deltas,
        ];
      }
      const message: ChatMessage = {
        type: "ai",
        payload: { type: "tool", event: nextEvent },
      };
      if (index === -1) messages.push(message);
      else messages[index] = message;
      return messages;
    });
  }

  function applyRunMessageEvent(event: AgentRunStreamEvent, runId: string) {
    if (event.run_id !== runId) return;
    if (isAgentRunEndType(event.type) || event.type === "agent.session.turn.interaction.required") {
      streamSmoother.flushRun(runId);
      if (isAgentRunEndType(event.type)) {
        updateMessages((messages) =>
          messages.map((message) => {
            const item = chatMessageEvent(message);
            if (message.payload.type !== "tool" || item?.type !== "tool_call" ||
                item.run_id !== runId || !["pending", "running"].includes(String(item.status)))
              return message;
            return {
              ...message,
              payload: {
                ...message.payload,
                event: {
                  ...item,
                  status: event.status === "cancelled" || event.status === "interrupted"
                    ? event.status : "stopped",
                },
              },
            };
          }),
        );
      }
      return;
    }
    const threadId = event.thread_id;
    if (event.type === "agent.session.turn.output_text.snapshot") {
      if (typeof event.message_id !== "string" || typeof event.text !== "string") return;
      streamSmoother.flushRun(runId);
      appendAiText([{
        messageId: event.message_id, content: event.text, threadId, runId, createdAt: event.created_at,
      }], true);
      return;
    }
    if (event.type === "agent.session.turn.output_text.delta" ||
        event.type === "agent.session.turn.reasoning.delta") {
      if (typeof event.message_id !== "string" || typeof event.delta !== "string" || !event.delta) return;
      if (event.type === "agent.session.turn.reasoning.delta") {
        appendReasoning(event, event.message_id, threadId, event.delta);
      } else {
        streamSmoother.pushChunk({
          messageId: event.message_id, content: event.delta, threadId, runId, createdAt: event.created_at,
        });
      }
      return;
    }
    if (event.type !== "agent.session.state.updated") {
      const toolCallId = asWireString(event.tool_call_id);
      if (!toolCallId) return;
      const patch: Record<string, unknown> = {};
      const identity: ToolCallIdentity = { toolCallId };
      switch (event.type) {
        case "agent.session.turn.tool_call.added":
          identity.messageId = asWireString(event.message_id);
          identity.index = typeof event.index === "number" ? event.index : 0;
          if (event.name) patch.name = event.name;
          if (event.args !== undefined) patch.args = event.args;
          break;
        case "agent.session.turn.tool.started":
          patch.status = "running";
          if (event.tool_name) patch.name = event.tool_name;
          if (event.input !== undefined && event.input !== null) patch.args = event.input;
          break;
        case "agent.session.turn.tool.output.delta":
          patch.output_deltas = [event.delta];
          break;
        case "agent.session.turn.tool.finished":
        case "agent.session.turn.tool.result":
          patch.status = hasToolErrorStatus(event.output) ? "error" : "completed";
          patch.output = event.output;
          break;
        case "agent.session.turn.tool.error":
          patch.status = "error";
          patch.error = event.message;
          break;
        default:
          return;
      }
      upsertToolCall(event, threadId, identity, patch);
      return;
    }
    const messages = getMessages();
    const index = messages.findIndex((message) => {
      const item = chatMessageEvent(message);
      return (
        message.type === "ai" &&
        message.payload.type === "tool" &&
        item?.run_id === runId &&
        item?.thread_id === event.thread_id &&
        item?.name === "agent_state"
      );
    });
    if (!hasAgentTodo(event)) {
      if (index !== -1)
        updateMessages(messages.filter((_, position) => position !== index));
      return;
    }
    const toolMessage: ChatMessage = {
      type: "ai",
      payload: { type: "tool", event: { ...event, name: "agent_state" } },
    };
    if (index === -1) updateMessages([...messages, toolMessage]);
    else {
      const next = [...messages];
      next[index] = toolMessage;
      updateMessages(next);
    }
  }

  function abortEarlierLoad() {
    paginationGeneration.current += 1;
    earlierRequest.current?.abort();
    earlierRequest.current = null;
  }

  function resetMessageRuntime() {
    streamSmoother.reset();
    toolActivities.current.clear();
    replay.current = null;
  }

  function clearMessages() {
    abortEarlierLoad();
    resetMessageRuntime();
    update((previous) => ({
      ...previous,
      messages: [],
      nextBeforeMessageId: null,
      loadingEarlier: false,
    }));
  }

  function setThread(thread: ThreadMetadataResponse | null) {
    if (current.current.thread?.thread_id !== thread?.thread_id) {
      abortEarlierLoad();
      replay.current = null;
    }
    update((previous) => ({
      ...previous,
      thread,
      ...(previous.thread?.thread_id !== thread?.thread_id
        ? { loadingEarlier: false }
        : {}),
    }));
  }

  function clearThread() {
    setThread(null);
  }

  function setMessages(
    messages: ThreadMessageResponse[],
    nextBeforeMessageId?: number | string | null,
  ) {
    toolActivities.current.clear();
    replay.current = null;
    update((previous) => ({
      ...previous,
      messages: messages.flatMap(toChatMessages),
      nextBeforeMessageId:
        nextBeforeMessageId === undefined
          ? previous.nextBeforeMessageId
          : nextBeforeMessageId,
    }));
  }

  function prependMessages(
    olderMessages: ThreadMessageResponse[],
    nextBeforeMessageId: number | string | null,
  ) {
    update((previous) => {
      const existingIds = new Set<string | number>();
      for (const item of previous.messages) {
        const id = chatMessageId(item);
        if (typeof id === "number" || typeof id === "string") {
          existingIds.add(id);
        }
      }
      const seenIncoming = new Set<string | number>();
      const uniqueOlder: ThreadMessageResponse[] = [];
      const run = replay.current;
      for (const message of olderMessages) {
        if (
          (run?.hasOutput && message.role !== "user" && message.run?.run_id === run.runId) ||
          existingIds.has(message.message_id) ||
          seenIncoming.has(message.message_id)
        ) {
          continue;
        }
        seenIncoming.add(message.message_id);
        uniqueOlder.push(message);
      }
      return {
        ...previous,
        messages: [...uniqueOlder.flatMap(toChatMessages), ...previous.messages],
        nextBeforeMessageId,
        loadingEarlier: false,
      };
    });
  }

  async function loadEarlierMessages(options?: {
    messageLimit?: number;
    onBeforePrepend?: () => void;
  }): Promise<boolean> {
    const snapshot = current.current;
    const threadId = snapshot.thread?.thread_id;
    const beforeId = snapshot.nextBeforeMessageId;
    if (!threadId || beforeId === null || snapshot.loadingEarlier) {
      return false;
    }

    const generation = paginationGeneration.current;
    const controller = new AbortController();
    earlierRequest.current = controller;
    update((previous) => ({ ...previous, loadingEarlier: true }));

    try {
      const detail = await getThreadDetail(threadId, controller.signal, {
        before_message_id: beforeId,
        ...(options?.messageLimit !== undefined
          ? { message_limit: options.messageLimit }
          : {}),
      });
      if (
        controller.signal.aborted ||
        paginationGeneration.current !== generation ||
        current.current.thread?.thread_id !== threadId
      ) {
        return false;
      }
      options?.onBeforePrepend?.();
      prependMessages(detail.messages, detail.next_before_message_id ?? null);
      return true;
    } catch (caught) {
      if (
        !controller.signal.aborted &&
        paginationGeneration.current === generation
      ) {
        update((previous) => ({ ...previous, loadingEarlier: false }));
      }
      throw caught;
    } finally {
      if (earlierRequest.current === controller) {
        earlierRequest.current = null;
      }
    }
  }

  function resetThread() {
    abortEarlierLoad();
    resetMessageRuntime();
    update(() => initialThreadState());
  }

  return {
    state,
    getState,
    setThread,
    clearThread,
    setMessages,
    prependMessages,
    loadEarlierMessages,
    clearRunStreamMessages,
    applyRunMessageEvent,
    flushStream: streamSmoother.flushThread,
    flushRunStream: streamSmoother.flushRun,
    resetStream: streamSmoother.reset,
    clearMessages,
    addOptimisticMessage,
    removeOptimisticMessage,
    resetThread,
  };
}
