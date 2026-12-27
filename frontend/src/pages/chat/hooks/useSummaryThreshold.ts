import { useEffect, useState } from "react"
import { getAgentContext } from "@/api/agent"

// 会话接口没有公开创建时的配置快照。只保留当前配置的阈值作为参考。
export function useSummaryThreshold(agentId: string | undefined) {
  const [value, setValue] = useState<{ id: string; threshold: number } | null>(null)
  useEffect(() => {
    setValue(null)
    if (!agentId) return
    const request = new AbortController()
    void getAgentContext(agentId, request.signal).then(({ summary_threshold }) => {
      if (!request.signal.aborted && Number.isSafeInteger(summary_threshold) && summary_threshold > 0) {
        setValue({ id: agentId, threshold: summary_threshold })
      }
    }).catch(() => {
      // 读取配置失败时仍可查看真实用量。
      if (!request.signal.aborted) setValue(null)
    })
    return () => request.abort()
  }, [agentId])
  return value && value.id === agentId ? value.threshold : null
}
