import { useState } from "react";
import { ShieldQuestion } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog";
import { useTranslation } from "@/i18n";
import type { InteractionRequired } from "@/pages/chat/types";

interface Props {
  interaction: InteractionRequired;
  actor?: string;
  disabled: boolean;
  initiallyOpen?: boolean;
  submit: (answers: Record<string, string>) => void;
}

function imageTarget(question: string): string {
  try {
    const model: unknown = JSON.parse(question)?.image_model;
    if (typeof model === "string" && /^openai:[\w.-]+$/.test(model)) return "OpenAI (api.openai.com)";
    if (typeof model === "string" && /^dashscope:[\w.-]+$/.test(model)) return "DashScope (dashscope.aliyuncs.com)";
  } catch {
    // An unreadable target can only be rejected.
  }
  return "";
}

export function HumanApprovalModal({ interaction, actor, disabled, initiallyOpen = true, submit }: Props) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(initiallyOpen);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const { questions } = interaction;
  const count = questions.filter(({ question_id }) => answers[question_id]).length;
  const valid = questions.length > 0 && questions.every(({ tool_name, options, question }) =>
    (tool_name === "execute" || tool_name === "write_file" || tool_name === "edit_file" ||
      tool_name === "generate_image" || tool_name === "edit_image") &&
    Boolean(question) && options.some(({ value }) => value === "approve") &&
    options.some(({ value }) => value === "reject"),
  );
  const complete = valid && count === questions.length;
  function confirm() {
    if (!complete || disabled) return;
    setOpen(false);
    submit(answers);
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger render={<Button variant="outline" />} disabled={disabled} className="max-w-full">
        <ShieldQuestion />
        <span className="truncate">{t("Review tool calls")}{actor && ` · ${actor}`}</span>
        <span className="text-xs tabular-nums">{count}/{questions.length}</span>
      </DialogTrigger>
      <DialogContent showCloseButton={false} className="max-h-[90dvh] grid-rows-[auto_minmax(0,1fr)_auto] sm:max-w-xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <ShieldQuestion className="size-5" />{t("Review tool calls")}
          </DialogTitle>
          <DialogDescription>
            {actor && <span className="block break-all font-medium text-foreground">{actor}</span>}
            {t("Only approved actions will run. Closing this dialog keeps them on hold.")}
          </DialogDescription>
        </DialogHeader>
        <div className="grid min-w-0 gap-3 overflow-y-auto overscroll-contain">
          {!valid && <p role="alert" className="text-sm text-destructive">{t("Invalid tool request")}</p>}
          {questions.map(({ question_id, tool_name, question }, index) => {
            const image = tool_name === "generate_image" || tool_name === "edit_image";
            const target = image ? imageTarget(question) : "";
            return (
              <section key={question_id} aria-label={tool_name} className="grid min-w-0 gap-2 rounded-xl border p-3">
                <div className="flex items-center gap-2">
                  <span className="text-xs text-muted-foreground">{index + 1}/{questions.length}</span>
                  <span className="font-mono text-sm font-medium">{tool_name}</span>
                </div>
                {image && (
                  <p className={target ? "text-sm" : "text-sm text-destructive"}>
                    {!target ? t("Image provider unavailable. Reject this request and check the image model settings.") : tool_name === "edit_image"
                      ? t("Send this prompt and the selected image’s pixels to {{target}} for one edit. The provider may charge even if the request times out.", { target })
                      : t("Send this prompt to {{target}} to generate one image. The provider may charge even if the request times out.", { target })}
                  </p>
                )}
                <pre className="overflow-x-auto rounded-lg bg-muted p-3 text-xs leading-relaxed whitespace-pre-wrap [overflow-wrap:anywhere]">{question}</pre>
                <div className="flex justify-end gap-2">
                  {(["reject", "approve"] as const).map((decision) => {
                    const selected = answers[question_id] === decision;
                    return (
                      <Button key={decision} type="button" disabled={disabled || !valid || (decision === "approve" && image && !target)}
                        aria-pressed={selected}
                        variant={selected ? decision === "reject" ? "destructive" : "default" : "outline"}
                        onClick={() => setAnswers((previous) => ({ ...previous, [question_id]: decision }))}>
                        {decision === "reject" ? t("Reject") : t("Approve")}
                      </Button>
                    );
                  })}
                </div>
              </section>
            );
          })}
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={() => setOpen(false)}>{t("Close")}</Button>
          <Button disabled={disabled || !complete} onClick={confirm}>
            {t("Submit decisions")} ({count}/{questions.length})
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
