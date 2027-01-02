import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CodePanel } from "@/components/run/code-panel";
import { Feed } from "@/components/run/feed";
import { NowBar } from "@/components/run/now-bar";
import { event } from "@/test/events";

Element.prototype.scrollTo = () => {}; // jsdom has no layout

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("NowBar", () => {
  it("announces the step, and keeps the ticking clock out of the announcement", () => {
    vi.useFakeTimers();
    const started = [event(1, "node_started", { node: "read_ticket" })];
    const { rerender } = render(<NowBar events={started} />);
    const status = screen.getByRole("status");
    const announced = status.textContent;
    expect(screen.getByRole("timer").textContent).toMatch(/since the last step/);
    expect(status.contains(screen.getByRole("timer"))).toBe(false);

    act(() => vi.advanceTimersByTime(5000));
    expect(status.textContent).toBe(announced); // the clock moved, the region didn't

    rerender(
      <NowBar
        events={[
          ...started,
          event(2, "node_finished", { node: "read_ticket" }),
          event(3, "node_started", { node: "plan" }),
        ]}
      />,
    );
    expect(screen.getByRole("status").textContent).not.toBe(announced);
  });
});

describe("Feed", () => {
  it("is not a live region, and a keyboard can reach it to scroll", () => {
    render(<Feed items={[]} />);
    const list = screen.getByRole("list", { name: "Live feed" });
    expect(list.getAttribute("aria-live")).toBeNull();
    expect(list.tabIndex).toBe(0);
    expect(screen.getByRole("heading", { name: "Live feed" })).toBeTruthy();
  });
});

describe("CodePanel", () => {
  const write = event(1, "tool_call", {
    role: "developer",
    code: { path: "src/app/faq/page.tsx", content: "x".repeat(500) },
  });

  it("types the code in bit by bit", () => {
    render(<CodePanel events={[write]} />);
    expect(screen.getByText("src/app/faq/page.tsx")).toBeTruthy();
    expect(document.querySelector("pre")?.textContent).not.toContain("x".repeat(500));
  });

  it("shows it all at once for visitors who asked for less motion", () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === "(prefers-reduced-motion: reduce)",
      addEventListener: () => {},
      removeEventListener: () => {},
    }));
    render(<CodePanel events={[write]} />);
    expect(document.querySelector("pre")?.textContent).toContain("x".repeat(500));
    expect(document.querySelector("pre")?.tabIndex).toBe(0);
  });
});
