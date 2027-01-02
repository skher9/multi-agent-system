import { describe, expect, it } from "vitest";

import { refreshDelay, type Run, statusOf } from "@/lib/runs/use-runs";

const run = (status: string) => ({ status }) as Run;

describe("statusOf", () => {
  it("puts each status in the filter people would look for it under", () => {
    expect(statusOf(run("waiting_for_plan_approval")).group).toBe("needs");
    expect(statusOf(run("blocked")).group).toBe("needs");
    expect(statusOf(run("running"))).toMatchObject({ group: "running", live: true });
    expect(statusOf(run("ready_to_merge")).group).toBe("done");
    expect(statusOf(run("failed")).group).toBe("stopped");
  });

  it("reads an unknown status in words instead of breaking", () => {
    expect(statusOf(run("some_new_state"))).toEqual({
      label: "some new state",
      tone: "plain",
      group: "stopped",
    });
  });
});

describe("refreshDelay", () => {
  it("asks often only while a run is live", () => {
    expect(refreshDelay([run("running"), run("failed")])).toBe(10_000);
    expect(refreshDelay([run("ready_to_merge"), run("stalled")])).toBe(60_000);
    expect(refreshDelay([])).toBe(60_000);
  });

  it("backs off after an error", () => {
    expect(refreshDelay(undefined)).toBe(30_000);
  });
});
