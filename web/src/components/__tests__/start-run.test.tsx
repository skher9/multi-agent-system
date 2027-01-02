import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ GET: vi.fn(), POST: vi.fn() }));
const router = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock("@/lib/api/client", () => ({ api }));
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  usePathname: () => "/runs",
  useSearchParams: () => new URLSearchParams(),
}));

import { StartRun } from "@/components/start-run";

const DEMO = {
  repo: "skher9/agent-playground",
  repo_url: "https://github.com/skher9/agent-playground",
  jira_site: "https://acme.atlassian.net",
  jira_project: "KAN",
  board_url: null,
};
const OWN = {
  available: true,
  ready: true,
  project_id: 7,
  jira: { site: "https://me.atlassian.net", project_key: "ME", email: "a@b.c" },
  github: { repo: "me/app", login: "me" },
};

/** GET answers: the demo project, the account's credits and own project. */
function account({ left = 3, own = null as object | null } = {}) {
  api.GET.mockImplementation(async (path: string) => {
    if (path === "/project") return { data: DEMO };
    if (path === "/me/credits") return { data: { left, total: 3 } };
    if (path === "/me/project") return { data: own ?? { ...OWN, ready: false, jira: null } };
    throw new Error(`unexpected GET ${path}`);
  });
}

const answer = (status: number, error?: unknown) => ({
  data: undefined,
  error,
  response: new Response(null, { status }),
});

async function describeChange(
  title = "Add a contact page",
  details = "A form with name and email",
) {
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("What should change?"), title);
  await user.type(screen.getByLabelText("What must be true when it's done?"), details);
  await user.click(screen.getByRole("button", { name: "Start run" }));
  return user;
}

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

describe("StartRun", () => {
  it("starts a demo run, counts the credit, and opens the live page with the job", async () => {
    account();
    api.POST.mockResolvedValue({
      data: { job_id: "job-9", ticket: "KAN-31" },
      response: new Response(null, { status: 202 }),
    });
    render(<StartRun />);
    expect(await screen.findByText("3 of 3 free runs left")).toBeTruthy();
    await describeChange();
    expect(api.POST).toHaveBeenCalledWith("/runs/new", {
      body: {
        title: "Add a contact page",
        details: "A form with name and email",
        approve_plan: false,
        figma_url: "",
      },
    });
    expect(router.push).toHaveBeenCalledWith("/runs/KAN-31?job=job-9");
    expect(screen.getByText("2 of 3 free runs left")).toBeTruthy();
  });

  it("starts a ticket on the user's own project, key upper-cased", async () => {
    account({ own: OWN });
    api.POST.mockResolvedValue({ data: { job_id: "job-2" }, response: new Response() });
    render(<StartRun />);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Jira ticket key"), " me-12 ");
    await user.click(screen.getByRole("button", { name: "Start run" }));
    expect(api.POST).toHaveBeenCalledWith("/runs", {
      body: { ticket: "ME-12", approve_plan: false, figma_url: "", project_id: 7 },
    });
    expect(router.push).toHaveBeenCalledWith("/runs/ME-12?project=7&job=job-2");
  });

  it.each([
    [403, { detail: "you've used your 3 free runs" }, "You've used your 3 free runs."],
    [
      422,
      { detail: [{ msg: "too short" }] },
      "Give the change a title (5+ characters) and say what must be true when it's done (20+ characters).",
    ],
    [500, undefined, "Couldn't start the run. Please try again."],
  ])("explains a %i in words", async (status, error, message) => {
    account();
    api.POST.mockResolvedValue(answer(status, error));
    render(<StartRun />);
    await describeChange();
    expect(screen.getByText(message)).toBeTruthy();
    expect(router.push).not.toHaveBeenCalled();
    expect(screen.getByText("3 of 3 free runs left")).toBeTruthy(); // nothing spent
  });

  it("offers to log in again when the login expired", async () => {
    account();
    api.POST.mockResolvedValue(answer(401));
    render(<StartRun />);
    await describeChange();
    expect(screen.getByRole("link", { name: "Log in again" }).getAttribute("href")).toBe(
      "/login?next=%2Fruns",
    );
    expect(router.push).not.toHaveBeenCalled();
  });

  it("names a bad Figma link on a 422", async () => {
    account();
    api.POST.mockResolvedValue(answer(422, { detail: [] }));
    render(<StartRun />);
    const user = userEvent.setup();
    await user.type(
      await screen.findByPlaceholderText("Figma design link (optional)"),
      "https://x.io/a",
    );
    await describeChange();
    expect(screen.getByText(/doesn't look like a Figma design link/)).toBeTruthy();
  });

  it("disables the button while the run is starting", async () => {
    account();
    let finish: (value: unknown) => void = () => {};
    api.POST.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    render(<StartRun />);
    await describeChange();
    expect(screen.getByRole("button", { name: "Starting…" })).toHaveProperty("disabled", true);
    finish(answer(500));
    expect(await screen.findByRole("button", { name: "Start run" })).toHaveProperty(
      "disabled",
      false,
    );
  });

  it("can't start a run with no free runs left", async () => {
    account({ left: 0 });
    render(<StartRun />);
    expect(await screen.findByText("0 of 3 free runs left")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Start run" })).toHaveProperty("disabled", true);
    expect(screen.getByText(/used your free runs/)).toBeTruthy();
  });
});
