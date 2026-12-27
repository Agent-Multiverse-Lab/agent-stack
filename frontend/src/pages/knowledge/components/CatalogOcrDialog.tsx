import { useEffect, useRef, useState } from "react"
import { ActivityIcon, CheckIcon } from "lucide-react"

import { checkOcrHealth, loadOcrOptions, type OcrEngine, type OcrStatus } from "@/api/knowledge-ocr"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"

type Props = {
  onClose: () => void
  selection?: {
    engine?: OcrEngine
    extensions: string[]
    onChoose: (engine?: OcrEngine) => void
  }
}

const labels: Record<OcrStatus, string> = {
  healthy: "Ready",
  configured: "Configured only",
  unhealthy: "Health check failed",
  unavailable: "Unavailable",
}

export function CatalogOcrDialog({ onClose, selection }: Props) {
  const { t } = useTranslation()
  const [engines, setEngines] = useState<OcrEngine[]>()
  const [loadFailed, setLoadFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [status, setStatus] = useState<Map<string, OcrStatus>>()
  const [checking, setChecking] = useState(false)
  const [checkFailed, setCheckFailed] = useState(false)
  const request = useRef<AbortController | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setLoadFailed(false)
    loadOcrOptions(signal).then((values) => {
      if (!signal.aborted) setEngines(values)
    }).catch(() => {
      if (!signal.aborted) setLoadFailed(true)
    })
    return () => {
      controller.abort()
      request.current?.abort()
    }
  }, [attempt])

  async function check() {
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setChecking(true)
    setCheckFailed(false)
    setStatus(undefined)
    try {
      const results = await checkOcrHealth(controller.signal)
      if (!controller.signal.aborted) setStatus(results)
    } catch {
      if (!controller.signal.aborted) setCheckFailed(true)
    } finally {
      request.current = null
      if (!controller.signal.aborted) setChecking(false)
    }
  }

  const candidates = engines?.map(engine => {
    const health = status?.get(engine.id)
    const unsupported = selection?.extensions.filter(ext => !engine.extensions.includes(ext)) ?? []
    return { engine, health, unsupported, blocked: unsupported.length > 0 || health === "unavailable" || health === "unhealthy" }
  })
  const canDisable = selection?.extensions.every(ext => ext === ".pdf")
  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent className="z-[111] flex max-h-[85dvh] w-[640px] max-w-[94vw] flex-col"
        overlayClassName="z-[110]" forceRenderOverlay>
        <DialogHeader className="pr-7">
          <DialogTitle>{t("OCR engines")}</DialogTitle>
          <DialogDescription>
            {t("Check service status on demand. Configured services have not verified connectivity.")}
          </DialogDescription>
        </DialogHeader>
        <div className="min-h-0 space-y-3 overflow-y-auto p-1">
          {selection && (
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="outline" size="sm" aria-pressed={!selection.engine}
                onClick={() => selection.onChoose()}>{t("Server default")}</Button>
              {canDisable && <Button variant="outline" size="sm" aria-pressed={selection.engine?.id === "disable"}
                onClick={() => selection.onChoose({ id: "disable", name: t("PDF text only"), extensions: [".pdf"] })}>
                {t("PDF text only")}
              </Button>}
              {!canDisable && <span className="text-xs text-muted-foreground">{t("Images require OCR.")}</span>}
            </div>
          )}
          {loadFailed ? (
            <div role="alert" className="flex items-center justify-between gap-2 text-sm text-destructive">
              {t("Could not load OCR engines.")}
              <Button size="sm" variant="outline" onClick={() => setAttempt(value => value + 1)}>{t("Retry")}</Button>
            </div>
          ) : !candidates ? <p role="status">{t("Loading…")}</p>
            : !candidates.length ? <p role="status">{t("The server returned no OCR engines with supported formats.")}</p>
            : (
              <>
                {candidates.every(({ blocked }) => blocked) && (
                  <p role="status" className="text-sm text-muted-foreground">
                    {t("No engine matches the required formats and reported service availability.")}
                  </p>
                )}
                <ul className="divide-y rounded-lg border px-3">
                  {candidates.map(({ engine, health, unsupported, blocked }) => (
                    <li key={engine.id} className="flex items-center justify-between gap-3 py-3">
                      <div className="min-w-0 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="break-words font-medium">{engine.name}</span>
                          <Badge variant={health === "healthy" ? "success" : health === "unhealthy" || health === "unavailable" ? "destructive" : "secondary"}>
                            {t(health ? labels[health] : status ? "Status unknown" : "Not checked")}
                          </Badge>
                        </div>
                        <p className="text-xs text-muted-foreground">{engine.extensions.join(" · ")}</p>
                        {unsupported.length > 0 && (
                          <p className="text-xs text-destructive">
                            {t("Unsupported formats in this import: {{formats}}", { formats: unsupported.join(", ") })}
                          </p>
                        )}
                      </div>
                      {selection && <Button size="sm" variant="outline" disabled={blocked || checking}
                        aria-label={t("Select {{name}}", { name: engine.name })} aria-pressed={selection.engine?.id === engine.id}
                        onClick={() => selection.onChoose(engine)}>
                        {selection.engine?.id === engine.id && <CheckIcon aria-hidden="true" />}{t("Select")}
                      </Button>}
                    </li>
                  ))}
                </ul>
              </>
            )}
          {checkFailed && <p role="alert" className="text-sm text-destructive">{t("Could not check OCR status. Try again.")}</p>}
        </div>
        <DialogFooter className="flex-wrap">
          <Button variant="outline" onClick={onClose}>{t("Close")}</Button>
          <Button disabled={checking || !engines?.length} onClick={() => void check()}>
            {checking ? <Spinner /> : <ActivityIcon aria-hidden="true" />}
            {checking ? t("Checking OCR status…") : t("Check OCR status")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
