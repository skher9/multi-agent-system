import { describe, expect, it } from "vitest";

import { needOf } from "@/components/runs-board";
import type { Run } from "@/lib/runs/use-runs";

const run = (status: string, extra: Partial<Run> = {}) => ({ status, demo: true, ...extra }) as Run;

describe("needOf", () => {
  it("sends a paused plan to the run's page, not Jira", () => {
    expect(needOf(run("waiting_for_plan_approval"))[1]).toContain("on the run's page");
  });

  it("asks for a review when the run left a PR", () => {
    expect(needOf(run("needs_human", { pr_url: "https://github.com/o/r/pull/1" }))[0]).toBe(
      "has a PR that needs your review",
    );
    expect(needOf(run("needs_human"))[0]).toBe("needs a person");
  });

  it("keeps demo visitors off Jira; own projects answer there", () => {
    expect(needOf(run("blocked"))[1]).not.toContain("Jira");
    expect(needOf(run("blocked", { demo: false }))[1]).toContain("Jira ticket");
  });
});
