import { act, cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { RunWindow } from "@/components/run/run-window";
import type { RunEvent, RunView } from "@/lib/runs/types";

const feedItem = vi.hoisted(() => vi.fn());
vi.mock("@/lib/runs/feed", async (original) => {
  const real = await original<typeof import("@/lib/runs/feed")>();
  feedItem.mockImplementation(real.feedItem);
  return { ...real, feedItem };
});

// jsdom has no layout: the feed's auto-scroll needs a stand-in
Element.prototype.scrollTo = () => {};

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function steps(count: number): RunEvent[] {
  return Array.from({ length: count }, (_, i) => ({
    id: i + 1,
    kind: "step",
    data: { role: "developer", text: `step ${i + 1}` },
    agentRunId: 1,
    createdAt: new Date(Date.UTC(2027, 0, 1, 0, 0, i)).toISOString(),
  }));
}

describe("RunWindow", () => {
  it("makes each event's feed item once, however often it re-renders", () => {
    vi.useFakeTimers();
    const events = steps(30);
    const run: RunView = { ticket: "KAN-1", title: "t", prUrl: null, events };
    const { rerender } = render(<RunWindow run={run} replay />);
    for (let i = 0; i < events.length; i++) act(() => vi.advanceTimersByTime(2000)); // one by one
    rerender(<RunWindow run={{ ...run, events: [...events] }} replay />); // a poll's new array
    expect(feedItem).toHaveBeenCalledTimes(30);
  });
});
