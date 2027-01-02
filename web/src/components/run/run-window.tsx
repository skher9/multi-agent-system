"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";

import { feedItem, type FeedItem } from "@/lib/runs/feed";
import { stagesFrom } from "@/lib/runs/stages";
import { testsFrom } from "@/lib/runs/tests";
import type { RunEvent, RunView } from "@/lib/runs/types";

import { Button } from "@/components/button";
import { Card } from "@/components/ui/card";
import { Chip } from "@/components/ui/chip";

import { CodePanel } from "./code-panel";
import { Feed } from "./feed";
import { NowBar } from "./now-bar";
import { ResultCard } from "./result-card";
import { Pipeline } from "./pipeline";
import { TestingPanel } from "./testing-panel";

// Replay pacing: real gaps are minutes long, so squeeze each into this range.
const MIN_STEP_MS = 250;
const MAX_STEP_MS = 1400;
const SPEEDUP = 20;

// Each event's feed item, made once: the window re-renders on every stagger step and
// every poll, and the events themselves never change once they've arrived
const itemCache = new WeakMap<RunEvent, FeedItem | null>();

function itemFor(event: RunEvent): FeedItem | null {
  if (!itemCache.has(event)) itemCache.set(event, feedItem(event));
  return itemCache.get(event) ?? null;
}

function delayBefore(run: RunView, index: number): number {
  const event = run.events[index];
  const previous = run.events[index - 1];
  if (!event || !previous) return MIN_STEP_MS;
  const gap = (Date.parse(event.createdAt) - Date.parse(previous.createdAt)) / SPEEDUP;
  return Math.min(MAX_STEP_MS, Math.max(MIN_STEP_MS, gap));
}

function duration(run: RunView, shown: number): string {
  const first = run.events[0];
  const last = run.events[shown - 1];
  if (!first || !last) return "0s";
  const seconds = Math.round((Date.parse(last.createdAt) - Date.parse(first.createdAt)) / 1000);
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}

/**
 * The run window: the pipeline on the left, the live feed on the right, the run's
 * numbers on top. With replay, it plays the events one by one as if live. With live,
 * events arriving later play in the same way, and the PR shows as it comes.
 */
export function RunWindow({
  run,
  replay = false,
  live = false,
  stopped = false,
  onDecided,
}: {
  run: RunView;
  replay?: boolean;
  live?: boolean;
  stopped?: boolean; // live runs: it ended, failed or paused
  onDecided?: (jobId: string) => void; // live runs: a plan decision was sent
}) {
  const total = run.events.length;
  const [shown, setShown] = useState(replay ? 0 : total);

  useEffect(() => {
    if (shown >= total) return;
    // Live: show what arrived at once (a short stagger keeps it readable); replay: paced
    const wait = live ? 60 : delayBefore(run, shown);
    const timer = setTimeout(() => setShown((n) => n + 1), wait);
    return () => clearTimeout(timer);
  }, [run, shown, total, live]);

  const events = useMemo(() => run.events.slice(0, shown), [run, shown]);
  const stages = useMemo(() => stagesFrom(events), [events]);
  const items = useMemo(
    () => events.map(itemFor).filter((item): item is FeedItem => item !== null),
    [events],
  );
  const tests = useMemo(() => testsFrom(events), [events]);
  const finished = shown >= total;
  const working = live && !stopped;
  const thinkingRole = working ? lastRole(events) : null;
  const showNumbers = finished || live;

  return (
    <section className="space-y-4">
      <Card
        as="header"
        tone="butter"
        className="flex flex-wrap items-center gap-x-6 gap-y-3 py-5! sm:py-5!"
      >
        <div className="mr-auto min-w-0">
          <h1 className="flex flex-wrap items-center gap-3 font-display text-3xl sm:text-4xl">
            <Chip tone="butter" mono className="text-base">
              {run.ticket}
            </Chip>
            {run.title || (live ? "Fetching the ticket…" : "")}
          </h1>
          {run.links && <RunLinksRow run={run} />}
        </div>
        <Stat label="Time">{duration(run, shown)}</Stat>
        <Stat label="PR">
          {showNumbers && run.prUrl ? (
            <a href={run.prUrl} className="underline" target="_blank" rel="noreferrer">
              Open
            </a>
          ) : (
            "—"
          )}
        </Stat>
        {replay && (
          <span className="flex gap-2">
            <Button type="button" variant="ghost" size="sm" onClick={() => setShown(0)}>
              Replay
            </Button>
            {!finished && (
              <Button type="button" variant="ghost" size="sm" onClick={() => setShown(total)}>
                Skip to end
              </Button>
            )}
          </span>
        )}
      </Card>

      {working && <NowBar events={events} />}
      {live && stopped && <ResultCard run={run} events={events} onDecided={onDecided} />}
      <TestingPanel tests={tests} />

      <div className="grid gap-4 md:grid-cols-[15rem_minmax(0,1fr)] xl:grid-cols-[14rem_minmax(0,1fr)_minmax(0,1.2fr)]">
        <Pipeline stages={stages} />
        <Feed items={items} thinkingRole={thinkingRole} />
        <div className="md:col-span-2 xl:col-span-1">
          <CodePanel events={events} />
        </div>
      </div>
    </section>
  );
}

function Stat({ label, children }: { label: string; children: ReactNode }) {
  return (
    <span className="text-sm">
      <span className="text-muted">{label} </span>
      <span className="font-medium tabular-nums">{children}</span>
    </span>
  );
}

function lastRole(events: RunView["events"]): string {
  for (let i = events.length - 1; i >= 0; i--) {
    const role = events[i]?.data.role;
    if (typeof role === "string") return role;
  }
  return "reader";
}

/** Where the work lives: the Jira ticket and board, the repo, the agent's branch. */
function RunLinksRow({ run }: { run: RunView }) {
  const links = run.links;
  if (!links) return null;
  const items = [
    { label: "Jira ticket", href: links.ticketUrl },
    { label: "Board", href: links.boardUrl },
    { label: links.repo ?? "Repo", href: links.repoUrl },
    { label: `Branch agent/${run.ticket}`, href: links.branchUrl },
    { label: "Pull request", href: run.prUrl },
  ].filter((item): item is { label: string; href: string } => Boolean(item.href));
  return (
    <p className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs">
      {items.map((item) => (
        <a
          key={item.label}
          href={item.href}
          target="_blank"
          rel="noreferrer"
          className="text-muted underline-offset-4 hover:text-ink hover:underline"
        >
          {item.label} ↗
        </a>
      ))}
    </p>
  );
}
