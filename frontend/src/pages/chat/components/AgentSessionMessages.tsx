import { Fragment } from "react"
import { useTranslation } from "@/i18n"
import type { HistoryInspection } from "@/pages/chat/message-inspection"
import { buildChatRenderItems } from "@/pages/chat/chat-render-items"
import type { ChatMessage as Message } from "@/pages/chat/types"
import { ChatMessage } from "./ChatMessage"
import { CooperationReceipts } from "./CooperationTool"

interface Props {
  inspections?: HistoryInspection["runs"]
  messages: Message[]
  threadId: string | undefined
  currentRunId: string | null
  status: string | null
  active: boolean
  waiting: boolean
  startedAt?: number | null
}

const day = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" })
const clock = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit" })

function ConversationTime({ timestamp }: { timestamp: number }) {
  const { t } = useTranslation()
  const date = day.format(timestamp)
  const now = new Date()
  const today = day.format(now)
  const label = date === today ? t("Today")
    : date === day.format(now.getTime() - 86_400_000) ? t("Yesterday")
    : date.slice(0, 4) === today.slice(0, 4) ? date.slice(5) : date
  return (
    <time className="-mb-2 text-center text-[13px] text-muted-foreground" dateTime={new Date(timestamp).toISOString()}>
      {label} {clock.format(timestamp)}
    </time>
  )
}

export function AgentSessionMessages(props: Props) {
  const items = buildChatRenderItems(props.messages, {
    inspections: props.inspections,
    threadId: props.threadId,
    currentRunId: props.currentRunId,
    status: props.status,
    active: props.active,
    waiting: props.waiting,
    startedAt: props.startedAt,
  })

  return (
    <CooperationReceipts items={items}>
      {items.map((item, index) => {
        const previous = items[index - 1]
        const finished = previous?.kind === "agent_run" ? previous.finishedAt : null
        const sent = item.kind === "human" ? item.sentAt : null
        return <Fragment key={item.key}>
          {sent != null && finished !== null && sent - finished > 3_600_000 && <ConversationTime timestamp={sent} />}
          <ChatMessage item={item} />
        </Fragment>
      })}
    </CooperationReceipts>
  )
}
