import { useId, useState } from "react"
import { Check, ThumbsDown, ThumbsUp } from "lucide-react"
import {
  deleteAnswerFeedback, saveAnswerFeedback, type AnswerFeedback, type FeedbackRating,
} from "@/api/answer-feedback"
import { Button } from "@/components/ui/button"
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog"
import { Label } from "@/components/ui/label"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { useTranslation } from "@/i18n"

const ratings = [
  { rating: "like", label: "Helpful answer", Icon: ThumbsUp },
  { rating: "dislike", label: "Unhelpful answer", Icon: ThumbsDown },
] as const

const presets = {
  like: [
    "Solved my problem", "Followed my instructions", "Clear and accurate",
    "High-quality code or output", "Fast and efficient", "Anticipated my needs",
  ],
  dislike: [
    "Incorrect or incomplete", "Ignored my instructions", "Off topic",
    "Lost context", "Code or execution issues", "Slow or unreliable",
  ],
}

interface AnswerFeedbackControlProps {
  threadId: string
  messageId: number
  initial: AnswerFeedback | null
}

export function AnswerFeedbackControl({ threadId, messageId, initial }: AnswerFeedbackControlProps) {
  const { t, i18n } = useTranslation()
  const [saved, setSaved] = useState(initial)
  const [rating, setRating] = useState<FeedbackRating | null>(null)
  const [selected, setSelected] = useState<string[]>([])
  const [comments, setComments] = useState("")
  const [pending, setPending] = useState<"save" | "withdraw" | null>(null)
  const [error, setError] = useState("")
  const commentsId = useId()
  const separator = i18n.language.startsWith("zh") ? "；" : "; "
  const reason = [selected.join(separator), comments.trim()].filter(Boolean).join("\n\n")
  const length = Array.from(reason).length
  const isPositive = rating === "like"
  const RatingIcon = isPositive ? ThumbsUp : ThumbsDown

  function handleOpen(next: FeedbackRating) {
    const text = saved?.rating === next ? saved.reason : ""
    const [first, ...rest] = text.split("\n\n")
    const options = presets[next].map(key => t(key))
    const parts = first.split(separator)
    const hasPresets = parts.every(part => options.includes(part))
    setSelected(hasPresets ? parts : [])
    setComments(hasPresets ? rest.join("\n\n") : text)
    setRating(next)
    setError("")
  }

  async function handleSubmit(action: "save" | "withdraw") {
    if (!rating || pending) return
    setPending(action)
    setError("")
    try {
      if (action === "withdraw") {
        await deleteAnswerFeedback(threadId, messageId)
        setSaved(null)
      } else {
        setSaved(await saveAnswerFeedback(threadId, messageId, { rating, reason }))
      }
      setRating(null)
    } catch {
      setError(action === "withdraw"
        ? t("Could not withdraw feedback. Please try again.")
        : t("Could not save feedback. Your draft is still here. Please try again."))
    } finally {
      setPending(null)
    }
  }

  return (
    <div className="flex items-center gap-1">
      {ratings.map(({ rating: value, label, Icon }) => (
        <Button
          key={value}
          variant="ghost"
          size="icon-sm"
          aria-label={t(label)}
          title={t(label)}
          aria-pressed={saved?.rating === value}
          className="text-muted-foreground aria-pressed:bg-accent aria-pressed:text-primary"
          onClick={() => handleOpen(value)}
        >
          <Icon aria-hidden="true" />
        </Button>
      ))}
      {rating && (
        <Dialog open disablePointerDismissal onOpenChange={open => {
          if (!open && !pending) setRating(null)
        }}>
          <DialogContent className="max-h-[90dvh] overflow-y-auto" showCloseButton={!pending}>
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2 pr-6">
                <RatingIcon className="size-5" aria-hidden="true" />
                {t(isPositive ? "What worked well?" : "What could be improved?")}
              </DialogTitle>
              <DialogDescription>
                {t("Administrators will only see your rating, selected reasons and comments. Your conversation and account details are excluded.")}
              </DialogDescription>
            </DialogHeader>
            <fieldset>
              <legend className="mb-2 font-medium">{t("Reasons (optional)")}</legend>
              <div className="flex flex-wrap gap-2">
                {presets[rating].map(key => {
                  const option = t(key)
                  const active = selected.includes(option)
                  return (
                    <Button
                      key={key}
                      variant={active ? "secondary" : "outline"}
                      size="xs"
                      aria-pressed={active}
                      disabled={!!pending}
                      onClick={() => setSelected(active ? selected.filter(item => item !== option) : [...selected, option])}
                    >
                      {active && <Check aria-hidden="true" />}
                      {option}
                    </Button>
                  )
                })}
              </div>
            </fieldset>
            <div className="grid gap-2">
              <Label htmlFor={commentsId}>{t("Comments (optional)")}</Label>
              <Textarea
                id={commentsId}
                className="max-h-48 min-h-24"
                placeholder={t(isPositive ? "Which steps or results helped you?" : "What did you expect instead?")}
                value={comments}
                onChange={event => setComments(event.target.value)}
                disabled={!!pending}
                aria-invalid={length > 2000}
              />
              <span className="text-right text-xs text-muted-foreground">{length}/2000</span>
              {length > 2000 && (
                <p role="alert" className="text-sm text-destructive">{t("Keep reasons and comments within 2,000 characters in total.")}</p>
              )}
              {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
            </div>
            <DialogFooter className="flex-wrap">
              {saved && (
                <Button variant="destructive" aria-busy={pending === "withdraw"} className="mr-auto" disabled={!!pending} onClick={() => void handleSubmit("withdraw")}>
                  {pending === "withdraw" && <Spinner aria-hidden="true" />}
                  {t("Withdraw feedback")}
                </Button>
              )}
              <Button variant="outline" disabled={!!pending} onClick={() => setRating(null)}>{t("Cancel")}</Button>
              <Button aria-busy={pending === "save"} disabled={!!pending || length > 2000} onClick={() => void handleSubmit("save")}>
                {pending === "save" && <Spinner aria-hidden="true" />}
                {t(saved ? "Update feedback" : "Submit feedback")}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </div>
  )
}
