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

  it("says why a run stopped in a plain sentence when the backend gives one", () => {
    const message = "The run went past its 40-minute limit, so it stopped.";
    expect(feedItem(event(1, "run_failed", { error: "timed_out", message }))?.detail).toBe(message);
    expect(feedItem(event(2, "run_failed", { error: "HTTPError" }))?.detail).toBe("HTTPError");
    expect(
      feedItem(event(3, "run_ended", { outcome: "budget_used", message: "Used up." })),
    ).toMatchObject({ tone: "bad", detail: "Used up." });
  });

  it("lists the reader's questions", () => {
    const read = {
      node: "read_ticket",
      ticket_status: "blocked",
      questions: 2,
      asked: ["A?", "B?"],
    };
    expect(feedItem(event(1, "node_finished", read))?.detail).toBe("A? · B?");
  });

  it("leaves out boxes it has no words for", () => {
    expect(feedItem(event(1, "node_started", { node: "a_future_box" }))).toBeNull();
  });
});
