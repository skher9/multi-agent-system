import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { StatusLabel } from "@/components/status-label";
import type { Run } from "@/lib/runs/use-runs";

afterEach(cleanup);

describe("StatusLabel", () => {
  it("names the status in words, with a pulsing dot while the run is live", () => {
    const { container } = render(<StatusLabel run={{ status: "running" } as Run} />);
    expect(screen.getByText("Running")).toBeTruthy();
    expect(container.querySelector(".animate-pulse")).not.toBeNull();
  });

  it("has no dot once the run has stopped", () => {
    const { container } = render(<StatusLabel run={{ status: "ready_to_merge" } as Run} />);
    expect(screen.getByText("PR ready")).toBeTruthy();
    expect(container.querySelector(".animate-pulse")).toBeNull();
  });
});
