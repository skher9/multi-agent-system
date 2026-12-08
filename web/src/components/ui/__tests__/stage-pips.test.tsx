import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { StagePips } from "@/components/ui/stage-pips";

afterEach(cleanup);

const pips = () => screen.getAllByRole("listitem");

describe("StagePips", () => {
  it("fills the boxes up to the current one and says where the run is", () => {
    render(<StagePips node="develop" finished={false} live={false} />);
    expect(screen.getByRole("list", { name: "Stage 3 of 5" })).toBeTruthy();
    expect(pips().map((pip) => pip.className.includes("bg-surface"))).toEqual([
      false,
      false,
      false,
      true,
      true,
    ]);
  });

  it("blinks the current box only while the run works on it", () => {
    render(<StagePips node="verify" finished={false} live />);
    expect(pips().map((pip) => pip.className.includes("animate-blink"))).toEqual([
      false,
      false,
      false,
      true,
      false,
    ]);
  });

  it("fills every box once the run is done", () => {
    render(<StagePips node="post_review" finished live={false} />);
    expect(pips().some((pip) => pip.className.includes("bg-surface"))).toBe(false);
  });
});
