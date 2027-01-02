import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LiveRun } from "@/components/run/live-run";

const GET = vi.hoisted(() => vi.fn());
const windowRenders = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/client", () => ({ api: { GET } }));
vi.mock("next/navigation", () => ({
  useParams: () => ({ ticket: "KAN-1" }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("@/components/run/run-window", () => ({
  RunWindow: ({ run }: { run: { events: unknown[] } }) => {
    windowRenders(run.events.length);
    return <p>{run.events.length} events</p>;
  },
}));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  GET.mockReset();
});

function timeline(events: { id: number }[]) {
  return {
    data: {
      ticket: "KAN-1",
      title: "KAN-1",
      pr_url: null,
      branch_url: null,
      project: { board_url: null, repo: null, repo_url: null },
      events: events.map(({ id }) => ({
        id,
        kind: "step",
        data: {},
        agent_run_id: null,
        created_at: "2027-01-01T00:00:00Z",
      })),
    },
    response: new Response(null, { status: 200 }),
  };
}

describe("LiveRun", () => {
  it("doesn't re-render the window for a poll with nothing new", async () => {
    vi.useFakeTimers();
    GET.mockResolvedValueOnce(timeline([{ id: 1 }])).mockResolvedValue(timeline([]));
    render(<LiveRun />);
    await act(async () => {});
    expect(screen.getByText("1 events")).toBeTruthy();
    const before = windowRenders.mock.calls.length;
    // Empty polls back off (lib/runs/polling.ts): a minute holds a few of them
    for (let i = 0; i < 30; i++) await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(GET.mock.calls.length).toBeGreaterThan(3);
    expect(windowRenders.mock.calls.length).toBe(before);
  });
});
