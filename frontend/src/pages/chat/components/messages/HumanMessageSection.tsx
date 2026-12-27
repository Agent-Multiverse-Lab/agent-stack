import { BookOpen, Bot, FileText, Folder, MessageSquare, Plug, WandSparkles } from "lucide-react"
import type { ThreadMessageAttachmentResponse } from "@/api/attachment"
import {
  getMentionDisplayLabel,
  parseMentionText,
  type MentionType,
} from "@/pages/chat/mentions"
import { Attachment } from "@/pages/chat/components/Attachment"
import { CopyMessageButton } from "./CopyMessageButton"

function MentionTokenIcon({
  type,
  value,
}: {
  type: MentionType
  value: string
}) {
  if (type === "file") {
    return value.endsWith("/") ? (
      <Folder className="size-3.5 shrink-0" />
    ) : (
      <FileText className="size-3.5 shrink-0" />
    )
  }
  if (type === "session") return <MessageSquare className="size-3.5 shrink-0" />
  if (type === "knowledge") return <BookOpen className="size-3.5 shrink-0" />
  if (type === "agent") return <Bot className="size-3.5 shrink-0" />
  if (type === "skill") return <WandSparkles className="size-3.5 shrink-0" />
  return <Plug className="size-3.5 shrink-0" />
}

interface HumanMessageSectionProps {
  content: string
  attachments: ThreadMessageAttachmentResponse[]
}

export function HumanMessageSection({
  content,
  attachments,
}: HumanMessageSectionProps) {
  const segments = parseMentionText(content)

  return (
    <article className="flex min-w-0 flex-col items-end gap-1.5">
      {content && (
        <div className="group/message relative max-w-[min(85%,calc(100%-2rem))] rounded-lg bg-message px-4 py-2 text-sm leading-6 tracking-[0.25px] text-foreground">
          <CopyMessageButton
            content={content}
            className="absolute right-full bottom-1.5 mr-0.5 pointer-fine:opacity-0 group-hover/message:opacity-100 focus-visible:opacity-100 data-[copied=true]:opacity-100"
          />
          <p className="m-0 whitespace-pre-wrap [overflow-wrap:anywhere]">
            {segments.map((segment) =>
              segment.kind === "text" ? (
                <span key={`text-${segment.start}-${segment.end}`}>
                  {segment.text}
                </span>
              ) : (
                <span
                  key={`mention-${segment.start}-${segment.end}`}
                  data-mention-type={segment.type}
                  data-mention-value={segment.value}
                  title={segment.raw}
                  className="inline-flex max-w-[min(100%,360px)] items-baseline gap-1 font-medium whitespace-nowrap text-selection-foreground"
                >
                  <span
                    className="relative top-[2px] ml-1 inline-flex shrink-0 items-center"
                    aria-hidden="true"
                  >
                    <MentionTokenIcon
                      type={segment.type}
                      value={segment.value}
                    />
                  </span>
                  <span className="min-w-0 truncate">
                    {getMentionDisplayLabel(segment.type, segment.value)}
                  </span>
                </span>
              ),
            )}
          </p>
        </div>
      )}
      {attachments.length > 0 && (
        <ul className="m-0 flex max-w-[95%] list-none flex-wrap justify-end gap-2 p-0 [&>li]:max-w-full">
          {attachments.map((item) => (
            <Attachment key={item.file_id} attachment={item} />
          ))}
        </ul>
      )}
    </article>
  )
}
