import { describe, expect, it } from "vitest";

import { feedItem } from "@/lib/runs/feed";
import { event } from "@/test/events";

describe("feedItem", () => {
  it("says in plain words what a box is doing, with the agent who does it", () => {
    expect(feedItem(event(1, "node_started", { node: "plan" }))).toMatchObject({
      role: "planner",
      tone: "info",
    });
  });

  it("shows a rejected finish as a problem, with our checks' reason", () => {
    expect(
      feedItem(event(1, "finish_rejected", { role: "developer", error: "lint failed" })),
    ).toMatchObject({
      tone: "bad",
      detail: "lint failed",
    });
  });

  it("counts an agent's tool calls in words", () => {
    expect(feedItem(event(1, "agent_finished", { tool_calls: 1 }))?.detail).toBe("1 tool call");
    expect(feedItem(event(2, "agent_finished", { tool_calls: 4 }))?.detail).toBe("4 tool calls");
  });

  it("leaves out boxes it has no words for", () => {
    expect(feedItem(event(1, "node_started", { node: "a_future_box" }))).toBeNull();
  });
});
