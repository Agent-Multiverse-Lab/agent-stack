import type { RunInspection } from "./message-inspection"
import type { ImagePreview } from "./image-result"
import type {
  ThreadMessageAttachmentResponse,
  UploadedAttachmentResponse,
} from "@/api/attachment"
import type {
  HumanQuestionResponse,
  InteractionRequiredResponse,
  ToolApprovalMode,
} from "@/api/agent-run"
import type { AnswerFeedback } from "@/api/answer-feedback"
import type { AnswerSource } from "./answer-sources"
import type { PresentedArtifact } from "@/pages/chat/artifacts"

export type JsonPrimitive = string | number | boolean | null
export type JsonValue =
  | JsonPrimitive
  | JsonValue[]
  | { [key: string]: JsonValue }

export type ToolCallArguments = JsonValue

export type ToolExecutionStatus =
  | "pending"
  | "running"
  | "completed"
  | "error"
  | "cancelled"
  | "interrupted"
  | "stopped"

export interface ChatMessagePayload extends Record<string, unknown> {
  type: "text" | "tool" | "audit"
  event: unknown
}

export interface ChatMessage {
  type: "ai" | "human"
  payload: ChatMessagePayload
}

export type HumanQuestion = HumanQuestionResponse
export type InteractionRequired = InteractionRequiredResponse

export interface AgentRunCreateInput {
  dispatchPolicy?: "enqueue" | "reject" | "steer"
  query: string
  agentId: string
  threadId: string
  attachmentFileIds: string[]
  modelSpec?: string
  toolApprovalMode?: ToolApprovalMode
}

export type ChatAttachment =
  | UploadedAttachmentResponse
  | ThreadMessageAttachmentResponse

export type AgentTodoStatus = "pending" | "in_progress" | "completed"

export interface AgentTodoItem {
  content: string
  status: AgentTodoStatus
}

export interface BaseContentBlock {
  messageId: string | number
}

export interface MarkdownBlock extends BaseContentBlock {
  kind: "markdown"
  sources?: AnswerSource[]
  feedback?: AnswerFeedback | null
  content: string
  attachments: ThreadMessageAttachmentResponse[]
}

export interface ReasoningBlock extends BaseContentBlock {
  kind: "reasoning"
  content: string
}

export interface ToolCallBlock extends BaseContentBlock {
  kind: "tool_call"
  toolCallId: string
  activityId?: string
  imagePreview?: ImagePreview
  name: string
  status: ToolExecutionStatus
  index?: number
  args?: ToolCallArguments
  output?: JsonValue
  progress?: string
  error?: string
}

export interface AgentTasksBlock extends BaseContentBlock {
  kind: "agent_tasks"
  todos: AgentTodoItem[]
}

export type AgentContentBlock =
  | MarkdownBlock
  | ReasoningBlock
  | ToolCallBlock
  | AgentTasksBlock

export type ChatRenderItem =
  | {
      kind: "human"
      sentAt?: number | null
      key: string
      messageId: string | number
      content: string
      attachments: ThreadMessageAttachmentResponse[]
    }
  | {
      kind: "agent_run"
      inspection?: RunInspection
      stopReason?: string
      key: string
      runId: string
      threadId?: string
      status: string | null
      active: boolean
      waiting: boolean
      startedAt: number | null
      finishedAt: number | null
      answerCreatedAt: number | null
      processBlocks: AgentContentBlock[]
      answerBlock: MarkdownBlock | null
      artifacts: PresentedArtifact[]
    }
