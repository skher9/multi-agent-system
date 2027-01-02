import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ResultCard, endingOf } from "@/components/run/result-card";
import { api } from "@/lib/api/client";
import type { RunView } from "@/lib/runs/types";
import { event } from "@/test/events";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const run = (extra: Partial<RunView> = {}): RunView => ({
  ticket: "KAN-4",
  title: "Add a contact page",
  prUrl: null,
  events: [],
  ...extra,
});

describe("endingOf", () => {
  it("says why a run failed in the backend's words", () => {
    const failed = event(2, "run_failed", { error: "timed_out", message: "Too long." });
    expect(endingOf(run(), [failed])).toMatchObject({
      title: "The run took too long",
      text: "Too long.",
    });
  });

  it("shows a demo ticket's questions, and that the run was free", () => {
    const events = [
      event(1, "node_finished", { node: "read_ticket", asked: ["Which pages?"] }),
      event(2, "run_ended", { outcome: "blocked" }),
    ];
    const ending = endingOf(run({ demo: true }), events);
    expect(ending?.questions).toEqual(["Which pages?"]);
    expect(ending?.text).toContain("didn't use a free run");
  });

  it("reads a used-up budget as a stop, not a success", () => {
    const end = event(3, "run_ended", { outcome: "budget_used", message: "Try tomorrow." });
    expect(endingOf(run(), [end])).toMatchObject({ tone: "rose", text: "Try tomorrow." });
  });
});

describe("ResultCard", () => {
  it("answers a paused plan from the page, naming the plan it answers", async () => {
    const post = vi
      .spyOn(api, "POST")
      .mockResolvedValue({ data: { job_id: "job-7" }, response: new Response() } as never);
    const decided = vi.fn();
    const paused = event(5, "run_paused", { waiting_for: "plan_approval", revision: 1 });
    render(<ResultCard run={run({ projectId: 3 })} events={[paused]} onDecided={decided} />);

    fireEvent.change(screen.getByLabelText(/what should change/i), {
      target: { value: "Reuse the Button" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Revise" }));

    await waitFor(() => expect(decided).toHaveBeenCalledWith("job-7"));
    expect(post).toHaveBeenCalledWith("/runs/{ticket}/plan-decision", {
      params: { path: { ticket: "KAN-4" }, query: { project_id: 3 } },
      body: { decision: "revise", feedback: "Reuse the Button", revision: 1 },
    });
  });

  it("offers to try a demo ticket again with its title", () => {
    const events = [
      event(1, "node_finished", { node: "read_ticket", asked: ["Which pages?"] }),
      event(2, "run_ended", { outcome: "blocked" }),
    ];
    render(<ResultCard run={run({ demo: true })} events={events} />);
    expect(screen.getByRole("link", { name: "Edit and try again" }).getAttribute("href")).toBe(
      "/runs?title=Add%20a%20contact%20page",
    );
    expect(screen.queryByRole("link", { name: /jira/i })).toBeNull();
  });
});
