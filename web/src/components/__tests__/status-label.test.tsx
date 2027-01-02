import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { StatusLabel } from "@/components/status-label";
import type { Run } from "@/lib/runs/use-runs";

afterEach(cleanup);

describe("StatusLabel", () => {
  it("names the status in words, marked live while the run is going", () => {
    render(<StatusLabel run={{ status: "running" } as Run} />);
    expect(screen.getByText("Running")).toBeTruthy();
    expect(screen.getByRole("img", { name: "Live" })).toBeTruthy();
  });

  it("is not marked live once the run has stopped", () => {
    render(<StatusLabel run={{ status: "ready_to_merge" } as Run} />);
    expect(screen.getByText("PR ready")).toBeTruthy();
    expect(screen.queryByRole("img", { name: "Live" })).toBeNull();
  });
});
