import { Avatar, Style } from "@dicebear/core"
import landscape from "@dicebear/styles/landscape.json" with { type: "json" }

const agentStyle = new Style(landscape)
const avatarCache = new Map<string, string>()

export function getAgentAvatarUrl(seed: string): string {
  const normalizedSeed = seed.trim() || "agent"
  const cached = avatarCache.get(normalizedSeed)
  if (cached) return cached

  const url = new Avatar(agentStyle, {
    seed: `agent:${normalizedSeed}`,
    size: 256,
  }).toDataUri()
  avatarCache.set(normalizedSeed, url)
  return url
}
