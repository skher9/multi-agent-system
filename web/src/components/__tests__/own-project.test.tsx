import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ GET: vi.fn(), PUT: vi.fn(), DELETE: vi.fn() }));
vi.mock("@/lib/api/client", () => ({ api }));

import { OwnProject } from "@/components/own-project";

const JIRA = { site: "https://me.atlassian.net", project_key: "ME", email: "me@x.io" };
const GITHUB = { repo: "me/app", login: "me" };
const project = (jira: object | null, github: object | null) => ({
  available: true,
  ready: Boolean(jira && github),
  project_id: jira && github ? 7 : null,
  jira,
  github,
});

const ok = (data: unknown) => ({ data, response: new Response() });
const refused = (status: number, error?: unknown) => ({
  data: undefined,
  error,
  response: new Response(null, { status }),
});

async function connectJira() {
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("Jira site"), "https://me.atlassian.net");
  await user.type(screen.getByLabelText("Your Jira email"), "me@x.io");
  await user.type(screen.getByLabelText("Project key"), "ME");
  await user.type(screen.getByLabelText("API token"), "atl-token-123");
  await user.click(screen.getByRole("button", { name: "Connect Jira" }));
}

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

describe("OwnProject", () => {
  it("says so when connecting your own project is switched off", async () => {
    api.GET.mockResolvedValue(ok({ ...project(null, null), available: false }));
    render(<OwnProject />);
    expect(await screen.findByText(/isn't switched on here yet/)).toBeTruthy();
  });

  it("says so when the connections can't be loaded", async () => {
    api.GET.mockResolvedValue(refused(500));
    render(<OwnProject />);
    expect(await screen.findByText(/Couldn't load your connections/)).toBeTruthy();
  });

  it("connects Jira and shows what it connected to", async () => {
    api.GET.mockResolvedValue(ok(project(null, null)));
    api.PUT.mockResolvedValue(ok(project(JIRA, null)));
    render(<OwnProject />);
    await connectJira();
    expect(api.PUT).toHaveBeenCalledWith("/me/jira", {
      body: {
        site: "https://me.atlassian.net",
        email: "me@x.io",
        api_token: "atl-token-123",
        project_key: "ME",
      },
    });
    expect(await screen.findByText("me.atlassian.net")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Connect GitHub" })).toBeTruthy();
  });

  it.each([
    [400, { detail: "Jira said the token is wrong" }, "Jira said the token is wrong"],
    [422, { detail: [{ msg: "Value error, use https" }] }, "use https"],
    [401, undefined, "Your login expired. Refresh the page and try again."],
  ])("shows why a %i connect was refused", async (status, error, message) => {
    api.GET.mockResolvedValue(ok(project(null, null)));
    api.PUT.mockResolvedValue(refused(status, error));
    render(<OwnProject />);
    await connectJira();
    expect(await screen.findByText(message)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Connect Jira" })).toHaveProperty("disabled", false);
  });

  it("asks before disconnecting, then shows the form again", async () => {
    api.GET.mockResolvedValueOnce(ok(project(JIRA, GITHUB))).mockResolvedValue(
      ok(project(JIRA, null)),
    );
    api.DELETE.mockResolvedValue({ response: new Response(null, { status: 204 }) });
    render(<OwnProject />);
    const user = userEvent.setup();
    await screen.findByText("me/app");
    const [, github] = screen.getAllByRole("button", { name: "Disconnect" });
    await user.click(github!);
    expect(screen.getByRole("link", { name: /revoke the token at GitHub/ })).toBeTruthy();
    expect(api.DELETE).not.toHaveBeenCalled();
    const confirm = screen.getAllByRole("button", { name: "Disconnect" }).at(-1)!;
    await user.click(confirm);
    expect(api.DELETE).toHaveBeenCalledWith("/me/{kind}", { params: { path: { kind: "github" } } });
    expect(await screen.findByRole("button", { name: "Connect GitHub" })).toBeTruthy();
  });

  it("renders what comes after from the same state", async () => {
    api.GET.mockResolvedValue(ok(project(JIRA, GITHUB)));
    render(<OwnProject after={(p) => <p>{p.ready ? "Ready to run" : "Not yet"}</p>} />);
    expect(await screen.findByText("Ready to run")).toBeTruthy();
  });
});
