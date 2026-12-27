import type { ModelUsage } from "@/api/thread"

// 悬浮提示用十进制缩写，详情和摘要设置中的 1 K 等于 1024 个 Token。
export function formatTokens(value: number, unit: 1000 | 1024 = 1024) {
  if (value < unit) return String(value)
  const millions = value >= unit * 1000
  return String(Number((value / (millions ? unit * 1000 : unit)).toPrecision(3))) + (millions ? "M" : "K")
}

export function contextUsage(latest: ModelUsage | null, thresholdK: number | null) {
  const used = latest?.input_tokens ?? null
  const limit = thresholdK !== null && thresholdK > 0 && Number.isSafeInteger(thresholdK * 1024)
    ? thresholdK * 1024 : null
  const ratio = used !== null && limit !== null ? Math.min(used / limit, 1) : null
  const tone = ratio === null ? "text-muted-foreground"
    : ratio >= 0.9 ? "text-destructive" : ratio >= 0.75 ? "text-warning" : "text-primary"
  return { used, limit, ratio, tone }
}

export type ContextUsage = ReturnType<typeof contextUsage>
