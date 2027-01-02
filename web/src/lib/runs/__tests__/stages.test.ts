import { describe, expect, it } from "vitest";

import { stageOf, stagesFrom } from "@/lib/runs/stages";
import { event } from "@/test/events";

const statuses = (events: Parameters<typeof stagesFrom>[0]) =>
  stagesFrom(events).map((stage) => stage.status);

describe("stagesFrom", () => {
  it("lights the box at work and marks the ones before it done", () => {
    const events = [
      event(1, "node_started", { node: "fetch_ticket" }),
      event(2, "node_started", { node: "plan" }),
      event(3, "node_started", { node: "develop" }),
    ];
    expect(statuses(events)).toEqual(["done", "done", "running", "waiting", "waiting"]);
  });

  it("counts the developer's subtasks from its separate agent runs", () => {
    const tool = (id: number, run: number) => ({
      ...event(id, "tool_call", { role: "developer" }),
      agentRunId: run,
    });
    const developer = stagesFrom([
      event(1, "node_started", { node: "develop" }),
      tool(2, 7),
      tool(3, 8),
    ])[2];
    expect(developer?.note).toBe("subtask 2");
  });

  it("shows a pause for plan approval and a failure where they happened", () => {
    const paused = [event(1, "node_started", { node: "plan" }), event(2, "run_paused")];
    expect(stagesFrom(paused)[1]).toMatchObject({
      status: "paused",
      note: "waiting for plan approval",
    });
    const failed = [
      event(1, "node_started", { node: "verify" }),
      event(2, "run_failed", { error: "boom" }),
    ];
    expect(stagesFrom(failed)[3]).toMatchObject({ status: "failed", note: "boom" });
  });

  it("finishes every running box when the run ends", () => {
    const events = [event(1, "node_started", { node: "review" }), event(2, "run_ended")];
    expect(statuses(events).at(-1)).toBe("done");
  });
});

describe("stageOf", () => {
  it("maps graph nodes to their box, and others to -1", () => {
    expect(stageOf("read_ticket")).toBe(0);
    expect(stageOf("post_review")).toBe(4);
    expect(stageOf("link_pr")).toBe(4);
    expect(stageOf("count_fix")).toBe(4);
    expect(stageOf("post_problem")).toBe(-1);
    expect(stageOf(null)).toBe(-1);
  });
});
