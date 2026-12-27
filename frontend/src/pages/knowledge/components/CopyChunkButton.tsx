import { useEffect, useRef, useState } from "react"
import { Check, Copy } from "lucide-react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"

export function CopyChunkButton({ value, content = false }: { value: string; content?: boolean }) {
  const { t } = useTranslation()
  const [copied, setCopied] = useState(false)
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined)
  const label = content ? t("Copy chunk text") : t("Copy chunk ID")

  useEffect(() => () => clearTimeout(timer.current), [])

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
      clearTimeout(timer.current)
      timer.current = setTimeout(() => setCopied(false), 1500)
      toast.success(content ? t("Chunk text copied") : t("Chunk ID copied"))
    } catch {
      toast.error(content ? t("Unable to copy chunk text") : t("Unable to copy chunk ID"))
    }
  }

  return (
    <Button type="button" variant="ghost" size={content ? "sm" : "icon-xs"}
      aria-label={label} title={label} onClick={handleCopy} disabled={!value}>
      {copied ? <Check /> : <Copy />}
      {content && t("Copy")}
    </Button>
  )
}
