import type { PhoneNumber } from "@/types";

/** Numbers this workspace can place calls from. */
export function callableNumbers(numbers: PhoneNumber[] | undefined): PhoneNumber[] {
  return (numbers ?? []).filter((n) => n.outbound_enabled && n.status === "active");
}

/**
 * The caller ID that goes with an agent: the number assigned to that agent, or the workspace's only callable number.
 * Returns undefined when it would be a guess (several numbers, none assigned to this agent).
 */
export function numberForAgent(numbers: PhoneNumber[] | undefined, agentId: string | undefined): PhoneNumber | undefined {
  const usable = callableNumbers(numbers);
  if (!agentId) return usable.length === 1 ? usable[0] : undefined;
  return usable.find((n) => n.inbound_agent_id === agentId) ?? (usable.length === 1 ? usable[0] : undefined);
}
