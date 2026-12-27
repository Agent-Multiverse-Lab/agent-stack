import { useEffect, useState } from "react"
import { Check, Copy } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"

export function CopyMessageButton({ content, className }: { content: string; className?: string }) {
  const { t } = useTranslation()
  const [copied, setCopied] = useState(false)
  const label = copied ? t("Message copied") : t("Copy message")

  useEffect(() => {
    if (!copied) return
    const timer = window.setTimeout(() => setCopied(false), 1500)
    return () => window.clearTimeout(timer)
  }, [copied])

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(content)
      setCopied(true)
    } catch {
      setCopied(false)
      toast.error(t("Could not copy message"))
    }
  }

  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-sm"
      aria-label={label}
      title={label}
      data-copied={copied}
      onClick={handleCopy}
      className={`${className ?? ""} ${copied ? "text-success" : "text-muted-foreground"}`}
    >
      {copied ? <Check aria-hidden className="size-3.5" /> : <Copy aria-hidden className="size-3.5" />}
    </Button>
  )
}
