import type { Schedule } from "@/api/schedule"

export function stateOf(item: Schedule) {
  if (item.enabled) return "Scheduled"
  if (!item.next_fire_at || (!item.interval_minutes && Date.parse(item.next_fire_at) <= Date.now())) return "Ended"
  return "Paused"
}
