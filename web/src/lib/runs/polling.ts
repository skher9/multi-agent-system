/**
 * How the live run page asks the API: often while something happens, less and less
 * while nothing does, and never from a hidden tab. Plain functions, so they're tested.
 */

import type { components } from "@/lib/api/schema";

export type Job = components["schemas"]["JobStatus"];

export const POLL_MS = 2_000;
const MAX_MS = 30_000;
export const GIVE_UP_MS = 10 * 60_000; // nothing at all for this long: stop and say so
const NOT_PICKED_UP_MS = 2 * 60_000;

/** The wait before the next try after one that brought nothing: doubles, up to 30 s. */
export function backoff(ms: number): number {
  return Math.min(ms * 2, MAX_MS);
}

// Where a queued job ended without a run to show (backend/workers/tasks.py)
const ENDED: Record<string, string> = {
  not_connected:
    "Your Jira or GitHub isn't connected any more. Reconnect it in Settings, then start the run again.",
  already_running: "This ticket was already running. This page shows that run as it goes.",
  superseded: "A newer run of this ticket replaced this one.",
  failed: "The run kept stopping the server, so it ended. Try again later.",
  not_waiting: "The plan was already answered, or replaced by a newer one.",
};

/** The job ended with nothing more to show on the page (it failed, was replaced, or
 * its ticket can't run): stop asking. "already_running" isn't one: that run goes on. */
export function jobEnded(job: Job | undefined): boolean {
  if (job?.status === "FAILURE") return true;
  return (
    job?.status === "SUCCESS" && String(job.result) in ENDED && job.result !== "already_running"
  );
}

/** What to tell someone waiting on a job, or null while there's nothing to say. */
export function jobNote(job: Job | undefined, waitedMs: number): string | null {
  if (job?.status === "FAILURE") return "The run couldn't start. Please try again.";
  if (job?.status === "SUCCESS") return ENDED[String(job.result)] ?? null;
  if (waitedMs >= NOT_PICKED_UP_MS && (!job || job.status === "PENDING"))
    return "The worker hasn't picked the run up yet. It may be restarting: check the status page.";
  return null;
}
