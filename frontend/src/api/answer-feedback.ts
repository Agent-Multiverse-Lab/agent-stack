import { sessionPath } from "@/api/agent-session"
import { apiClient } from "@/api/client"

export type FeedbackRating = "like" | "dislike"

export interface AnswerFeedback {
  rating: FeedbackRating
  reason: string
}

const feedbackPath = (threadId: string, messageId: number) =>
  `${sessionPath(threadId)}/items/${messageId}/feedback`

export async function saveAnswerFeedback(
  threadId: string, messageId: number, feedback: AnswerFeedback,
): Promise<AnswerFeedback> {
  const response = await apiClient.apiFetch(feedbackPath(threadId, messageId), {
    requiresAuth: true,
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rating: feedback.rating, reason: feedback.reason }),
  })
  return response.json()
}

export const deleteAnswerFeedback = (threadId: string, messageId: number) =>
  apiClient.apiDelete(feedbackPath(threadId, messageId), { requiresAuth: true })

export function listAnswerFeedback({ rating, before, signal }: {
  rating?: FeedbackRating
  before?: number
  signal: AbortSignal
}) {
  const params = new URLSearchParams({ limit: "20" })
  if (rating) params.set("rating", rating)
  if (before) params.set("before", String(before))
  return apiClient.apiGet<{ items: AnswerFeedback[]; next_before: number | null }>(
    `/api/agent/settings/answer-feedback?${params}`,
    { requiresAuth: true, signal, cache: "no-store" },
  )
}
