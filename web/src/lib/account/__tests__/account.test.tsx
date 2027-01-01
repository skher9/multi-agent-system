import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AccountProvider, useCredits, useOwnProject } from "@/lib/account/account";

const GET = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/client", () => ({ api: { GET } }));

afterEach(() => {
  cleanup();
  GET.mockReset();
});

function answer() {
  GET.mockImplementation(async (path: string) =>
    path === "/me/credits"
      ? { data: { left: 3, total: 3 } }
      : { data: { available: true, ready: false } },
  );
}

function Left({ name }: { name: string }) {
  const { credits, spendOne } = useCredits();
  const { project } = useOwnProject();
  return (
    <p>
      {name}: {credits?.left ?? "…"} {project ? "project" : ""}
      <button type="button" onClick={spendOne}>
        start from {name}
      </button>
    </p>
  );
}

describe("AccountProvider", () => {
  it("fetches credits and the project once for everything inside", async () => {
    answer();
    render(
      <AccountProvider>
        <Left name="stats" />
        <Left name="form" />
      </AccountProvider>,
    );
    await waitFor(() => expect(screen.getByText("stats: 3 project")).toBeTruthy());
    expect(GET.mock.calls.map(([path]) => path).sort()).toEqual(["/me/credits", "/me/project"]);
  });

  it("counts a started run down everywhere", async () => {
    answer();
    render(
      <AccountProvider>
        <Left name="stats" />
        <Left name="form" />
      </AccountProvider>,
    );
    await waitFor(() => expect(screen.getByText("form: 3 project")).toBeTruthy());
    fireEvent.click(screen.getByText("start from form"));
    expect(screen.getByText("stats: 2 project")).toBeTruthy();
    expect(screen.getByText("form: 2 project")).toBeTruthy();
  });

  it("lets a hook outside a provider fetch for itself", async () => {
    answer();
    render(<Left name="alone" />);
    await waitFor(() => expect(screen.getByText("alone: 3 project")).toBeTruthy());
    expect(GET).toHaveBeenCalledTimes(2);
  });
});
