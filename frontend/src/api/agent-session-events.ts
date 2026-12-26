/** 会话 SSE 的 type。请求排队事件使用独立的协议。 */
const terminalTypes = [
  "agent.session.turn.completed",
  "agent.session.turn.failed",
  "agent.session.turn.cancelled",
  "agent.session.turn.interrupted",
  "agent.session.turn.yielded",
] as const

const eventTypes = [
  ...terminalTypes,
  "agent.session.turn.started",
  "agent.session.turn.output_text.delta",
  "agent.session.turn.output_text.snapshot",
  "agent.session.turn.reasoning.delta",
  "agent.session.turn.tool_call.added",
  "agent.session.turn.tool.started",
  "agent.session.turn.tool.output.delta",
  "agent.session.turn.tool.finished",
  "agent.session.turn.tool.result",
  "agent.session.turn.tool.error",
  "agent.session.state.updated",
  "agent.session.turn.task.updated",
  "agent.session.turn.context_compression.started",
  "agent.session.turn.context_compression.completed",
  "agent.session.turn.context_compression.failed",
  "agent.session.turn.interaction.required",
  "agent.session.resync",
] as const

export type AgentSessionEventType = typeof eventTypes[number]
export type AgentRunEndType = typeof terminalTypes[number]

export function isAgentSessionEventType(type: unknown): type is AgentSessionEventType {
  return eventTypes.some(value => value === type)
}

export function isAgentRunEndType(type: string): type is AgentRunEndType {
  return terminalTypes.some(value => value === type)
}
