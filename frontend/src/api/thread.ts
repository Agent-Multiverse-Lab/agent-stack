import { postSessionCommand, sessionPath } from "@/api/agent-session";
import { apiClient } from "@/api/client";
import type { ThreadMessageAttachmentResponse } from "@/api/attachment";
import type {
  InteractionRequiredResponse,
  QueueStateResponse,
  ThreadRunMetadataResponse,
} from "@/api/agent-run";
import type { AnswerFeedback } from "@/api/answer-feedback";
import type { Agent } from "@/types/agent";

export interface TurnSummaryResponse {
  id: string;
  status: "queued" | "in_progress" | "requires_action" | "completed" | "failed" | "cancelled";
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  current_run_id: string | null;
  current_run: Omit<ThreadRunMetadataResponse, "metadata"> | null;
  result_run_id: string | null;
  waitpoint: { id: string | null; kind: string; run_id: string } | null;
  cancellation_pending: boolean;
}

export interface ThreadConfigSnapshot {
  model_spec?: string | null;
  skills?: string[] | null;
  preload_skills?: string[];
}

export interface ThreadMetadataResponse {
  config_snapshot?: ThreadConfigSnapshot;
  current_turn?: TurnSummaryResponse | null;
  thread_id: string;
  title: string;
  project_id: string | null;
  workdir_path?: string | null;
  pinned: boolean;
  pinned_at: string | null;
  agent_id: string;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface ThreadResponse extends ThreadMetadataResponse {
  uid: string;
}

export interface ModelUsage {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cache_read_tokens?: number | null;
  reasoning_tokens?: number | null;
}

export interface ThreadMessageResponse {
  is_model_operation?: boolean;
  usage?: ModelUsage | null;
  message_id: number;
  can_rate?: boolean;
  feedback?: AnswerFeedback | null;
  role: string;
  content: string;
  reasoning_content?: string;
  tool_calls?: {
    tool_call_id: string;
    name: string;
    args: Record<string, unknown>;
    status: string;
    output: unknown;
    error: string | null;
  }[];
  agent_state?: { agent_todo: { content: string; status: string }[] } | null;
  image_content: string | null;
  message_type: string;
  status: string;
  request_id: string | null;
  run: ThreadRunMetadataResponse | null;
  attachments: ThreadMessageAttachmentResponse[];
  // 消息计时：顺序、观察时间与单调耗时。
  // 后端一定返回；乐观消息与历史记录可能没有，因此保持可选。
  sequence?: number | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number | null;
  execution_status?: string | null;
  created_at: string;
  updated_at: string;
}

export interface QueuedRunRequestItem {
  request_id: string;
  dispatch_policy: string;
  model_spec?: string | null;
  queue_seq: number | null;
  content: string;
  created_at: string;
}

export interface ThreadDetailResponse {
  thread: ThreadMetadataResponse;
  messages: ThreadMessageResponse[];
  next_before_message_id?: number | string | null;
  active_run: ThreadRunMetadataResponse | null;
  pending_interaction: InteractionRequiredResponse | null;
  queued_requests?: QueuedRunRequestItem[];
  queue_state?: QueueStateResponse;
}

export interface GetThreadDetailOptions {
  before_message_id?: number | string;
  message_limit?: number;
}

export interface ThreadListResponse {
  items: ThreadMetadataResponse[];
  next_cursor: string | null;
  has_more?: boolean;
}

interface CreateThreadRequest {
  config_snapshot?: ThreadConfigSnapshot;
  agent_id: string;
  project_id?: string;
  metadata: Record<string, unknown>;
}

/**
 * 获取当前可用于发起会话的 Agent 列表。
 * @returns 可选 Agent 列表。
 */
export const listChatAgents = () =>
  apiClient.apiGet<Agent[]>("/api/v1/agents/", {
    requiresAuth: true,
  });

/**
 * 分页查询当前用户的会话列表，支持关键词、项目归属和置顶过滤。
 * @param options 查询与过滤选项（query、cursor、limit、project_id、unassigned、pinned）。
 * @returns 会话列表及游标分页信息。
 */
export const listThreads = (options?: {
  query?: string;
  cursor?: string;
  limit?: number;
  project_id?: string;
  unassigned?: boolean;
  pinned?: boolean;
}) => {
  const params = new URLSearchParams();
  if (options?.query) params.set("q", options.query);
  if (options?.cursor) params.set("after", options.cursor);
  if (options?.limit) params.set("limit", String(options.limit));
  if (options?.project_id !== undefined) params.set("project_id", options.project_id);
  if (options?.unassigned) params.set("unassigned", "true");
  if (options?.pinned !== undefined) params.set("is_pinned", String(options.pinned));
  const queryString = params.toString();
  const base = options?.query ? "/api/v1/agents/sessions/search" : "/api/v1/agents/sessions";
  const path = queryString ? `${base}?${queryString}` : base;
  return apiClient.apiGet<ThreadListResponse>(path, {
    requiresAuth: true,
  });
};

/**
 * 更新会话标题、默认配置或置顶状态。
 * @param threadId 会话 ID。
 * @param fields 需要更新的会话字段。
 * @returns 更新后的会话元数据。
 */
export const updateThread = async (
  threadId: string,
  fields: { title?: string; pinned?: boolean; config_snapshot?: ThreadConfigSnapshot },
): Promise<ThreadMetadataResponse> => {
  const response = await apiClient.apiFetch(
    sessionPath(threadId),
    {
      method: "POST",
      requiresAuth: true,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    },
  );
  return response.json();
};

/**
 * 重命名指定会话的标题。
 * @param threadId 会话 ID。
 * @param title 新的会话标题。
 * @returns 更新后的会话元数据。
 */
export const renameThread = (threadId: string, title: string) => updateThread(threadId, { title });

/**
 * 根据首轮用户输入为会话生成建议标题。
 * @param threadId 会话 ID。
 * @param query 用于生成标题的用户输入文本。
 * @returns 生成的标题对象。
 */
export const generateThreadTitle = (threadId: string, query: string) =>
  apiClient.apiPost<{ title: string }, { query: string }>(
    `${sessionPath(threadId)}/title-suggestion`,
    { query: query.replace(/\s+/g, " ").trim().slice(0, 2000) },
    { requiresAuth: true },
  );

/**
 * 软删除指定会话及其关联子对话。
 * @param threadId 会话 ID。
 * @returns 删除完成后的空响应。
 */
export const deleteThread = (threadId: string) =>
  apiClient.apiFetch(`${sessionPath(threadId)}/archive`, { requiresAuth: true, method: "POST" });

/**
 * 创建新会话。
 * @param agentId 绑定的 Agent 标识。
 * @param modelSpec 可选的 provider_id:model_id，写入会话初始 config_snapshot.model_spec。
 * @param projectId 可选的归属项目 UUID。
 * @param key 可选的创建幂等键。
 * @param knowledgeBaseIds 用户为本会话选择的知识库 ID，检索时由服务端复查权限。
 * @returns 新建会话的完整元数据。
 */
export const createThread = (
  agentId: string, modelSpec?: string, projectId?: string, key?: string, knowledgeBaseIds?: string[],
) =>
  postSessionCommand<ThreadResponse, CreateThreadRequest>(
    "/api/v1/agents/sessions",
    {
      agent_id: agentId,
      project_id: projectId,
      ...(modelSpec ? { config_snapshot: { model_spec: modelSpec } } : {}),
      metadata: {
        ...(knowledgeBaseIds?.length ? { knowledge_base_ids: knowledgeBaseIds } : {}),
      },
    },
    key,
  );

/**
 * 获取指定会话的详情、历史消息、活跃 Run 及待处理交互。
 * @param threadId 会话 ID。
 * @param signal 可选的取消信号。
 * @param options 可选的历史消息分页参数（before_message_id、message_limit）。
 * @returns 会话详情响应数据。
 */
export const getThreadDetail = (
  threadId: string,
  signal?: AbortSignal,
  options?: GetThreadDetailOptions,
) => {
  const params = new URLSearchParams();
  if (options?.before_message_id !== undefined) {
    params.set("before_message_id", String(options.before_message_id));
  }
  if (options?.message_limit !== undefined) {
    params.set("message_limit", String(options.message_limit));
  }
  const queryString = params.toString();
  const path = queryString
    ? `${sessionPath(threadId)}?${queryString}`
    : sessionPath(threadId);
  return apiClient.apiGet<ThreadDetailResponse>(path, {
    requiresAuth: true,
    signal,
  });
};
