import type { EventKind, RunEvent } from "@/lib/runs/types";

/** A run event as the API sends it, numbered in the order made. */
export function event(id: number, kind: EventKind, data: Record<string, unknown> = {}): RunEvent {
  return {
    id,
    kind,
    data,
    agentRunId: null,
    createdAt: new Date(2026, 11, 8, 10, 0, id).toISOString(),
  };
}
