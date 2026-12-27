import { useEffect, useState } from "react"
import { ApiError } from "@/api/client"

const always = () => true

/** 每轮请求结束后再计时。切换查询、提交操作或关闭抽屉时丢弃旧响应。 */
export function useTaskQuery<T>(
  load: (signal: AbortSignal) => Promise<T>,
  shouldPoll: (data: T) => boolean = always,
  enabled = true,
) {
  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState<{ load: typeof load; data?: T; error?: string }>()
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: ReturnType<typeof setTimeout>
    let failures = 0
    let running = false
    let stopped = false

    async function refresh() {
      if (running || stopped || document.hidden || signal.aborted) return
      clearTimeout(timer)
      running = true
      setLoading(true)
      try {
        const data = await load(signal)
        if (signal.aborted) return
        setResult({ load, data })
        stopped = !shouldPoll(data)
        failures = 0
      } catch (error) {
        if (signal.aborted) return
        stopped = error instanceof ApiError && [401, 403, 404, 422].includes(error.status)
        failures++
        setResult({ load, error: error instanceof Error ? error.message : "" })
      } finally {
        running = false
        if (!signal.aborted) {
          setLoading(false)
          if (!stopped) timer = setTimeout(refresh, Math.min(5000 * 2 ** failures, 30000))
        }
      }
    }

    void refresh()
    document.addEventListener("visibilitychange", refresh)
    return () => {
      controller.abort()
      clearTimeout(timer)
      document.removeEventListener("visibilitychange", refresh)
    }
  }, [load, revision, shouldPoll, enabled])

  const current = result?.load === load ? result : undefined
  return { data: current?.data, error: current?.error, loading: loading || !current, refresh: () => setRevision(v => v + 1) }
}
