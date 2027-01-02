"use client";

import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { api } from "@/lib/api/client";
import { GIVE_UP_MS, type Job, POLL_MS, backoff, jobEnded, jobNote } from "@/lib/runs/polling";
import type { components } from "@/lib/api/schema";
import type { EventKind, RunEvent, RunView } from "@/lib/runs/types";

import { LoginExpired } from "@/components/login-expired";

import { RunWindow } from "./run-window";

// After one of these, the run has stopped (for now): no need to keep asking
const STOPPED: EventKind[] = ["run_ended", "run_failed", "run_paused"];

type State =
  | { kind: "loading" }
  | { kind: "waiting" } // started, but the worker hasn't recorded anything yet
  | { kind: "error"; message: string }
  | { kind: "expired" } // the API no longer takes the login: asking again won't help
  | { kind: "run"; run: RunView; stopped: boolean };

/** A real run, live: asks the API for new events every 2 seconds while the tab is open,
 * less often while nothing comes, and plays them in. ?job=<id> is the queued job, asked
 * about while the run hasn't started. */
export function LiveRun() {
  const { ticket } = useParams<{ ticket: string }>();
  const search = useSearchParams();
  // Runs on the user's own project say which one; none = the demo
  const projectParam = Number(search.get("project"));
  const projectId = Number.isInteger(projectParam) && projectParam > 0 ? projectParam : undefined;
  const [state, setState] = useState<State>({ kind: "loading" });
  const [note, setNote] = useState<string | null>(null);
  // The job being watched (the run's, from ?job=, or a plan decision sent from here),
  // and the last event before it: the run counts as stopped only once something newer
  // stops it
  const [watching, setWatching] = useState({ job: search.get("job"), after: 0 });

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let current: RunView | null = null;
    let delay = POLL_MS;
    let job: Job | undefined;
    const started = Date.now();

    async function askJob() {
      if (!watching.job || job?.status === "SUCCESS" || job?.status === "FAILURE") return;
      const id = watching.job;
      job = await api
        .GET("/jobs/{job_id}", { params: { path: { job_id: id } } })
        .then((result) => result.data)
        .catch(() => undefined);
      if (!cancelled) setNote(jobNote(job, Date.now() - started));
    }

    function again(ms: number) {
      if (Date.now() - started > GIVE_UP_MS && !current) {
        setState({
          kind: "error",
          message: "Nothing has come in for 10 minutes. Check the status page, or start again.",
        });
        return;
      }
      timer = setTimeout(poll, ms);
    }
    let showing = false; // the run is on screen (not the waiting or error message)

    let asking = false; // one request at a time: showing the tab again mustn't start a second loop

    async function poll() {
      if (document.hidden) return; // a hidden tab asks nothing; showing it again resumes
      asking = true;
      const after = current?.events.at(-1)?.id ?? 0;
      const answer = await api
        .GET("/runs/{ticket}/events", {
          params: { path: { ticket }, query: { after, project_id: projectId } },
        })
        .catch(() => undefined);
      if (cancelled) return;
      await askJob();
      asking = false;
      if (cancelled) return;
      const data = answer?.data;
      if (!data) {
        showing = false;
        const status = answer?.response.status;
        if (status === 401) {
          setState({ kind: "expired" });
          return;
        }
        if (status === 404) setState({ kind: "waiting" });
        else if (!current) setState({ kind: "error", message: "Couldn't load the run. Retrying…" });
        delay = backoff(delay);
        again(delay);
        return;
      }
      const ended = jobEnded(job);
      if (showing && current && data.events.length === 0 && sameRun(current, data) && !ended) {
        delay = backoff(delay); // nothing new: no re-render
        again(delay);
        return;
      }
      const fresh: RunEvent[] = data.events
        .filter((e) => e.id > (current?.events.at(-1)?.id ?? 0))
        .map((e) => ({
          id: e.id,
          kind: e.kind as EventKind,
          data: e.data,
          agentRunId: e.agent_run_id ?? null,
          createdAt: e.created_at,
        }));
      current = {
        ticket: data.ticket,
        title: data.title === data.ticket ? "" : data.title,
        prUrl: data.pr_url ?? null,
        demo: data.demo,
        projectId,
        links: {
          ticketUrl: data.ticket_url ?? null,
          boardUrl: data.project.board_url ?? null,
          repo: data.project.repo ?? null,
          repoUrl: data.project.repo_url ?? null,
          branchUrl: data.branch_url ?? null,
        },
        events: [...(current?.events ?? []), ...fresh],
      };
      // Each run of a ticket starts with run_started: show only the latest one
      const lastStart = current.events.findLastIndex((e) => e.kind === "run_started");
      const latest = current.events.slice(Math.max(lastStart, 0));
      const stopped =
        latest.some((e) => STOPPED.includes(e.kind) && e.id > watching.after) || ended;
      setState({ kind: "run", run: { ...current, events: latest }, stopped });
      showing = true;
      delay = fresh.length > 0 ? POLL_MS : backoff(delay);
      if (!stopped) again(delay);
    }

    function onVisibility() {
      if (document.hidden || asking) return; // the request going on schedules the next
      clearTimeout(timer);
      delay = POLL_MS;
      poll();
    }
    document.addEventListener("visibilitychange", onVisibility);
    poll();
    return () => {
      cancelled = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [ticket, projectId, watching]);

  // The browser tab says how the run is doing, so it can be watched from another tab
  const tabTitle =
    state.kind !== "run"
      ? `${ticket} · Agent Dev Team`
      : `${state.stopped ? endMark(state.run) : "● Running"} · ${ticket}`;
  useEffect(() => {
    document.title = tabTitle;
  }, [tabTitle]);

  const noteLine = note && (
    <p role="status" className="rounded-xl border-ink-line bg-butter px-3 py-2 text-sm">
      {note}{" "}
      <Link href="/status" className="font-semibold underline underline-offset-2">
        Status page
      </Link>
    </p>
  );
  if (state.kind === "loading") return <p className="text-sm text-muted">Loading the run…</p>;
  if (state.kind === "waiting")
    return (
      <div className="space-y-3">
        <p className="text-sm text-muted">
          Waiting for <span className="font-mono text-ink">{ticket}</span> to start… This page
          updates by itself.
        </p>
        {noteLine}
      </div>
    );
  if (state.kind === "expired") return <LoginExpired />;
  if (state.kind === "error") return <p className="text-sm text-bad">{state.message}</p>;
  return (
    <div className="space-y-3">
      <p className="flex items-center gap-2 text-sm text-muted">
        {/* Announced when the run stops, so it's heard without watching the page */}
        <span role="status" className="flex items-center gap-2">
          {state.stopped ? (
            "Run stopped. Scroll the feed to see every step."
          ) : (
            <>
              <span aria-hidden className="size-2 animate-pulse rounded-full bg-ink" /> Live:
              updates by itself
            </>
          )}
        </span>
        <Link href="/runs" className="ml-auto hover:text-ink">
          All runs
        </Link>
      </p>
      {noteLine}
      <RunWindow
        run={state.run}
        live
        stopped={state.stopped}
        onDecided={(job) => {
          setNote(null);
          setWatching({ job, after: state.run.events.at(-1)?.id ?? 0 });
        }}
      />
    </div>
  );
}

function endMark(run: RunView): string {
  const end = [...run.events].reverse().find((e) => STOPPED.includes(e.kind));
  if (end?.kind === "run_failed") return "✗ Failed";
  if (end?.kind === "run_paused") return "⏸ Needs approval";
  return end?.data.outcome === "ready_to_merge" ? "✓ PR ready" : "! Needs you";
}

type Timeline = components["schemas"]["RunTimeline"];

/** The poll brought nothing the window shows: no events, and the same title and links. */
function sameRun(run: RunView, data: Timeline): boolean {
  return (
    run.prUrl === (data.pr_url ?? null) &&
    run.links?.branchUrl === (data.branch_url ?? null) &&
    run.title === (data.title === data.ticket ? "" : data.title)
  );
}
