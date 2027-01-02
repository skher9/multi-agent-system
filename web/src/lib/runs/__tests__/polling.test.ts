import { describe, expect, it } from "vitest";

import { backoff, jobEnded, jobNote } from "@/lib/runs/polling";

describe("backoff", () => {
  it("doubles the wait up to 30 seconds", () => {
    expect(backoff(2_000)).toBe(4_000);
    expect(backoff(20_000)).toBe(30_000);
    expect(backoff(30_000)).toBe(30_000);
  });
});

describe("jobNote", () => {
  it("explains a job that ended without a run to show", () => {
    const done = (result: string) => ({ job_id: "j", status: "SUCCESS" as const, result });
    expect(jobNote(done("not_connected"), 0)).toContain("isn't connected");
    expect(jobNote(done("already_running"), 0)).toContain("already running");
    expect(jobNote(done("blocked"), 0)).toBeNull(); // a run the page shows by itself
    expect(jobNote({ job_id: "j", status: "FAILURE" }, 0)).toContain("couldn't start");
  });

  it("says when no worker has picked the job up after two minutes", () => {
    const queued = { job_id: "j", status: "PENDING" as const };
    expect(jobNote(queued, 30_000)).toBeNull();
    expect(jobNote(queued, 121_000)).toContain("hasn't picked the run up");
  });
});

describe("jobEnded", () => {
  it("stops the page for jobs that end with nothing to show, not for a live run", () => {
    const done = (result: string) => ({ job_id: "j", status: "SUCCESS" as const, result });
    expect(jobEnded(done("superseded"))).toBe(true);
    expect(jobEnded(done("not_waiting"))).toBe(true);
    expect(jobEnded({ job_id: "j", status: "FAILURE" })).toBe(true);
    expect(jobEnded(done("already_running"))).toBe(false);
    expect(jobEnded(done("blocked"))).toBe(false);
    expect(jobEnded({ job_id: "j", status: "STARTED" })).toBe(false);
  });
});
