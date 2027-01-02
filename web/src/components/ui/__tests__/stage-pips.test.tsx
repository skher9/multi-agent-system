import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { StagePips } from "@/components/ui/stage-pips";

afterEach(cleanup);

const pips = () => screen.getAllByRole("listitem");
const states = () => pips().map((pip) => pip.getAttribute("aria-label")?.split(": ")[1]);
const current = () => pips().filter((pip) => pip.getAttribute("aria-current") === "step");

describe("StagePips", () => {
  it("marks the boxes before the current one done and says where the run is", () => {
    render(<StagePips node="develop" finished={false} live={false} />);
    expect(screen.getByRole("list", { name: "Stage 3 of 5" })).toBeTruthy();
    expect(states()).toEqual(["done", "done", "now", "to do", "to do"]);
    expect(current()).toHaveLength(1);
  });

  it("names the stage the run is on", () => {
    render(<StagePips node="plan" finished={false} live />);
    expect(current().map((pip) => pip.getAttribute("aria-label"))).toEqual(["Planner: now"]);
  });

  it("has no current box once the run is done", () => {
    render(<StagePips node="post_review" finished live={false} />);
    expect(states()).toEqual(["done", "done", "done", "done", "done"]);
    expect(current()).toHaveLength(0);
  });
});
