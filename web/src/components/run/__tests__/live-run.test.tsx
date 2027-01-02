import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { LiveRun } from "@/components/run/live-run";

const GET = vi.hoisted(() => vi.fn());
const windowRenders = vi.hoisted(() => vi.fn());
const search = vi.hoisted(() => ({ params: new URLSearchParams() }));
vi.mock("@/lib/api/client", () => ({ api: { GET } }));
vi.mock("next/navigation", () => ({
  useParams: () => ({ ticket: "KAN-1" }),
  usePathname: () => "/runs/KAN-1",
  useSearchParams: () => search.params,
}));
vi.mock("@/components/run/run-window", () => ({
  RunWindow: ({ run, stopped }: { run: { events: { kind: string }[] }; stopped: boolean }) => {
    windowRenders(run.events.length);
    return (
      <p>
        {run.events.length} events{stopped ? ", stopped" : ""}: {run.events.map((e) => e.kind)}
      </p>
    );
  },
}));

type Event = { id: number; kind?: string; data?: Record<string, unknown> };

function timeline(events: Event[]) {
  return {
    data: {
      ticket: "KAN-1",
      title: "KAN-1",
      pr_url: null,
      branch_url: null,
      demo: true,
      project: { board_url: null, repo: null, repo_url: null },
      events: events.map(({ id, kind = "step", data = {} }) => ({
        id,
        kind,
        data,
        agent_run_id: null,
        created_at: "2027-01-01T00:00:00Z",
      })),
    },
    response: new Response(null, { status: 200 }),
  };
}

const status = (code: number) => ({
  data: undefined,
  response: new Response(null, { status: code }),
});

/** The events endpoint answers from `answers` in order (the last one repeats). */
function serve(...answers: (ReturnType<typeof timeline> | ReturnType<typeof status> | Error)[]) {
  GET.mockImplementation(async (path: string) => {
    if (path !== "/runs/{ticket}/events") throw new Error(`unexpected ${path}`);
    const answer = answers.length > 1 ? answers.shift() : answers[0];
    if (answer instanceof Error) throw answer;
    return answer;
  });
}

const eventCalls = () => GET.mock.calls.filter(([path]) => path === "/runs/{ticket}/events");
const afterOf = (call: unknown[]) =>
  (call[1] as { params: { query: { after: number } } }).params.query.after;

async function wait(ms: number) {
  await act(async () => vi.advanceTimersByTimeAsync(ms));
}

function setHidden(hidden: boolean) {
  Object.defineProperty(document, "hidden", { configurable: true, value: hidden });
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  vi.useFakeTimers();
  search.params = new URLSearchParams();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  GET.mockReset();
  Object.defineProperty(document, "hidden", { configurable: true, value: false });
});

describe("LiveRun", () => {
  it("says it is waiting while the run hasn't started", async () => {
    serve(status(404));
    render(<LiveRun />);
    await wait(0);
    expect(screen.getByText(/to start… This page updates by itself/)).toBeTruthy();
  });

  it("plays the events in, then asks only for newer ones", async () => {
    serve(timeline([{ id: 1, kind: "run_started" }, { id: 2 }]), timeline([{ id: 3 }]));
    render(<LiveRun />);
    await wait(0);
    expect(screen.getByText(/^2 events/)).toBeTruthy();
    await wait(2000);
    expect(screen.getByText(/^3 events/)).toBeTruthy();
    expect(eventCalls().map(afterOf)).toEqual([0, 2]);
  });

  it("stops asking once the run has ended", async () => {
    serve(
      timeline([
        { id: 1, kind: "run_started" },
        { id: 2, kind: "run_ended" },
      ]),
    );
    render(<LiveRun />);
    await wait(0);
    expect(screen.getByText("Run stopped. Scroll the feed to see every step.")).toBeTruthy();
    await wait(60_000);
    expect(eventCalls()).toHaveLength(1);
  });

  it("stops and says so when the login expired", async () => {
    search.params = new URLSearchParams("project=7");
    serve(status(401));
    render(<LiveRun />);
    await wait(0);
    expect(screen.getByText(/Your login expired/)).toBeTruthy();
    // Back to this run after logging in, query included
    expect(screen.getByRole("link", { name: "Log in again" }).getAttribute("href")).toBe(
      "/login?next=%2Fruns%2FKAN-1%3Fproject%3D7",
    );
    await wait(60_000);
    expect(eventCalls()).toHaveLength(1);
  });

  it("keeps polling after a request fails once", async () => {
    serve(new Error("network down"), timeline([{ id: 1, kind: "run_started" }]));
    render(<LiveRun />);
    await wait(0);
    expect(screen.getByText("Couldn't load the run. Retrying…")).toBeTruthy();
    await wait(4000);
    expect(screen.getByText(/^1 events/)).toBeTruthy();
  });

  it("shows only the latest run of the ticket", async () => {
    serve(
      timeline([
        { id: 1, kind: "run_started" },
        { id: 2, kind: "run_failed" },
        { id: 3, kind: "run_started" },
        { id: 4 },
      ]),
    );
    render(<LiveRun />);
    await wait(0);
    expect(screen.getByText("2 events: run_startedstep")).toBeTruthy();
  });

  it("puts how the run is doing in the tab title", async () => {
    serve(
      timeline([{ id: 1, kind: "run_started" }]),
      timeline([{ id: 2, kind: "run_ended", data: { outcome: "ready_to_merge" } }]),
    );
    render(<LiveRun />);
    await wait(0);
    expect(document.title).toBe("● Running · KAN-1");
    await wait(2000);
    expect(document.title).toBe("✓ PR ready · KAN-1");
  });

  it("asks nothing from a hidden tab, and resumes when it is shown", async () => {
    serve(timeline([{ id: 1, kind: "run_started" }]), timeline([{ id: 2 }]));
    render(<LiveRun />);
    await wait(0);
    setHidden(true);
    await wait(240_000);
    expect(eventCalls()).toHaveLength(1);
    await act(async () => setHidden(false));
    await wait(0);
    expect(eventCalls()).toHaveLength(2);
  });

  it("backs off while the run keeps not starting", async () => {
    serve(status(404));
    render(<LiveRun />);
    await wait(0);
    await wait(60_000);
    // 2 s, 4 s, 8 s, 16 s, 30 s...: a handful in a minute, not 30
    expect(eventCalls().length).toBeGreaterThan(2);
    expect(eventCalls().length).toBeLessThan(8);
  });

  it("explains a queued job that failed while waiting", async () => {
    search.params = new URLSearchParams("job=job-1");
    GET.mockImplementation(async (path: string) =>
      path === "/jobs/{job_id}"
        ? { data: { id: "job-1", status: "FAILURE", result: "boom" } }
        : status(404),
    );
    render(<LiveRun />);
    await wait(0);
    expect(screen.getByRole("status").textContent).toContain(
      "The run couldn't start. Please try again.",
    );
  });

  it("doesn't re-render the window for a poll with nothing new", async () => {
    serve(timeline([{ id: 1 }]), timeline([]));
    render(<LiveRun />);
    await wait(0);
    expect(screen.getByText(/^1 events/)).toBeTruthy();
    const before = windowRenders.mock.calls.length;
    // Empty polls back off (lib/runs/polling.ts): a minute holds a few of them
    for (let i = 0; i < 30; i++) await wait(2000);
    expect(eventCalls().length).toBeGreaterThan(3);
    expect(windowRenders.mock.calls.length).toBe(before);
  });
});
