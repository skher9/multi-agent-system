import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Run } from "@/lib/runs/use-runs";

const api = vi.hoisted(() => ({ GET: vi.fn() }));
vi.mock("@/lib/api/client", () => ({ api }));
vi.mock("next/navigation", () => ({
  usePathname: () => "/runs",
  useSearchParams: () => new URLSearchParams(),
}));

import { Overview } from "@/components/runs-board";

let id = 0;
function run(status: string, minutes: number, extra: Partial<Run> = {}): Run {
  id += 1;
  return {
    ticket: `KAN-${id}`,
    project_id: 1,
    demo: true,
    title: `Run ${id}`,
    status,
    pr_url: null,
    node: null,
    started_at: "2027-01-01T10:00:00Z",
    updated_at: new Date(Date.parse("2027-01-01T10:00:00Z") + minutes * 60_000).toISOString(),
    ...extra,
  };
}

/** GET answers; `runs` as a number: /runs fails with that status. */
function serve(runs: Run[] | number) {
  api.GET.mockImplementation(async (path: string) => {
    if (path === "/runs")
      return typeof runs === "number"
        ? { data: undefined, response: new Response(null, { status: runs }) }
        : { data: runs, response: new Response(null, { status: 200 }) };
    if (path === "/me/credits") return { data: { left: 2, total: 3 } };
    if (path === "/me/project") return { data: { available: true, ready: false } };
    throw new Error(`unexpected GET ${path}`);
  });
}

const stat = (label: string) => screen.getByText(label).nextElementSibling?.textContent;
const rows = () =>
  within(screen.getByRole("region", { name: "All runs" }))
    .queryAllByRole("link")
    .map((link) => link.getAttribute("href"));

beforeEach(() => {
  id = 0;
  vi.clearAllMocks();
});
afterEach(cleanup);

describe("Overview", () => {
  it("shows the numbers: runs, PRs, the median run with a PR, free runs", async () => {
    serve([
      run("ready_to_merge", 5, { pr_url: "https://github.com/o/r/pull/1" }),
      run("ready_to_merge", 9, { pr_url: "https://github.com/o/r/pull/2" }),
      run("in_review", 40, { pr_url: "https://github.com/o/r/pull/3" }),
      run("failed", 90),
    ]);
    render(<Overview start={<p>start form</p>} />);
    expect(await screen.findByText("start form")).toBeTruthy();
    expect(stat("Runs")).toBe("4");
    expect(stat("Pull requests")).toBe("3");
    expect(stat("Typical run")).toBe("9 min"); // the failed 90-minute run has no PR
    await screen.findByText("Of 3 per account");
    expect(stat("Free runs left")).toBe("2");
  });

  it("filters the runs by group", async () => {
    serve([run("running", 1), run("ready_to_merge", 2), run("failed", 3)]);
    render(<Overview start={null} />);
    await screen.findByRole("region", { name: "All runs" });
    expect(rows()).toEqual(["/runs/KAN-1", "/runs/KAN-2", "/runs/KAN-3"]);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.getByRole("button", { name: "Done" }).getAttribute("aria-pressed")).toBe("true");
    expect(rows()).toEqual(["/runs/KAN-2"]);
    await user.click(screen.getByRole("button", { name: "Needs you" }));
    expect(screen.getByText("No runs here.")).toBeTruthy();
  });

  it("puts a run that needs a person up front, with what it needs", async () => {
    serve([run("needs_human", 4, { pr_url: "https://github.com/o/r/pull/9" })]);
    render(<Overview start={null} />);
    const panel = await screen.findByRole("complementary");
    expect(within(panel).getByRole("heading").textContent).toBe(
      "KAN-1 has a PR that needs your review",
    );
    expect(within(panel).getByRole("link", { name: "See the run" }).getAttribute("href")).toBe(
      "/runs/KAN-1",
    );
  });

  it("welcomes a new account with no runs", async () => {
    serve([]);
    render(<Overview start={null} />);
    expect(await screen.findByRole("heading", { name: "Your team is ready." })).toBeTruthy();
  });

  it("says so when the runs can't be loaded", async () => {
    serve(500);
    render(<Overview start={null} />);
    expect(await screen.findByText(/Couldn't load your runs/)).toBeTruthy();
  });

  it("stops asking and offers a way back in when the login expired", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serve(401);
    render(<Overview start={null} />);
    const link = await screen.findByRole("link", { name: "Log in again" });
    expect(link.getAttribute("href")).toBe("/login?next=%2Fruns");
    await vi.advanceTimersByTimeAsync(120_000);
    expect(api.GET.mock.calls.filter(([path]) => path === "/runs")).toHaveLength(1);
    vi.useRealTimers();
  });
});
