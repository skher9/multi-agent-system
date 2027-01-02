"use client";

import { useEffect, useState } from "react";

import type { Tone } from "@/components/ui/tone";

import { api } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";

export type Run = components["schemas"]["RunSummary"];

const LIVE_MS = 10_000; // while a run is going on
const IDLE_MS = 60_000; // nothing live: a slow check, so a new run still shows up
const ERROR_MS = 30_000;

/** How long until the runs are asked for again: soon only while one is live. */
export function refreshDelay(runs: Run[] | undefined): number {
  if (!runs) return ERROR_MS;
  return runs.some((run) => statusOf(run).live) ? LIVE_MS : IDLE_MS;
}

/** The latest runs, newest first, refreshed while the tab is open (every 10 seconds
 * while a run is live, else every minute). null while loading. `expired`: the API turned
 * the login down, so it stops asking until the person logs in again. */
export function useRuns(): { runs: Run[] | null; error: boolean; expired: boolean } {
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [error, setError] = useState(false);
  const [expired, setExpired] = useState(false);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let asking = false; // one request at a time: showing the tab again mustn't start a second loop
    let stopped = false; // the login expired: no more asking
    async function load() {
      if (document.hidden || stopped) return; // a hidden tab asks nothing; showing it again reloads
      asking = true;
      const answer = await api.GET("/runs").catch(() => undefined);
      asking = false;
      if (cancelled) return;
      if (answer?.response.status === 401) {
        stopped = true;
        setExpired(true);
        return;
      }
      const data = answer?.data;
      if (data) setRuns(data);
      setError(!data);
      timer = setTimeout(load, refreshDelay(data));
    }
    function onVisibility() {
      if (document.hidden || asking || stopped) return; // the request going on schedules the next
      clearTimeout(timer);
      load();
    }
    document.addEventListener("visibilitychange", onVisibility);
    load();
    return () => {
      cancelled = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, []);

  return { runs, error, expired };
}

export type RunGroup = "needs" | "running" | "done" | "stopped";

// How each feature status reads, its colour, its filter group, and whether work goes on
export const STATUS: Record<
  string,
  { label: string; tone: Tone; group: RunGroup; live?: boolean }
> = {
  running: { label: "Running", tone: "sky", group: "running", live: true },
  in_review: { label: "In review", tone: "sky", group: "running", live: true },
  waiting_for_plan_approval: { label: "Waiting for your approval", tone: "peach", group: "needs" },
  ready_to_merge: { label: "PR ready", tone: "mint", group: "done" },
  needs_human: { label: "Needs you", tone: "peach", group: "needs" },
  blocked: { label: "Questions on Jira", tone: "butter", group: "needs" },
  plan_rejected: { label: "Plan rejected", tone: "plain", group: "stopped" },
  failed: { label: "Failed", tone: "rose", group: "stopped" },
  timed_out: { label: "Took too long", tone: "rose", group: "stopped" },
  budget_used: { label: "Budget used", tone: "rose", group: "stopped" },
  // The server restarted mid-run; the run carries on by itself
  interrupted: { label: "Resuming", tone: "sky", group: "running", live: true },
  // Its worker stopped answering; the next run of the ticket takes over
  stalled: { label: "Stalled", tone: "rose", group: "stopped" },
  crash_loop: { label: "Kept crashing", tone: "rose", group: "stopped" },
};

/** A run's page. Runs on the user's own project name it, since ticket keys can repeat
 * across Jira sites. */
export function runHref(run: { ticket: string; project_id: number; demo: boolean }): string {
  return run.demo ? `/runs/${run.ticket}` : `/runs/${run.ticket}?project=${run.project_id}`;
}

/** A stable key for lists: the same ticket key can exist on the demo and on your project. */
export function runKey(run: Run): string {
  return `${run.project_id}-${run.ticket}`;
}

export function statusOf(run: Run) {
  return (
    STATUS[run.status] ?? {
      label: run.status.replaceAll("_", " "),
      tone: "plain" as const,
      group: "stopped" as const,
    }
  );
}

/** How long a run took (or has taken so far), e.g. "9 min". */
export function duration(run: Run): string {
  const ms = new Date(run.updated_at).getTime() - new Date(run.started_at).getTime();
  const minutes = Math.max(1, Math.round(ms / 60_000));
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

export function day(iso: string): string {
  return new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}
