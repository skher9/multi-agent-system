import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { MobileMenu } from "@/components/mobile-menu";

afterEach(cleanup);

const LINKS = [
  { href: "/#how", label: "How it works" },
  { href: "/runs/sample", label: "Watch a run" },
];

describe("MobileMenu", () => {
  it("opens and closes its links", async () => {
    render(<MobileMenu links={LINKS} />);
    const user = userEvent.setup();
    const button = screen.getByRole("button", { name: "Menu" });
    expect(button.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("link", { name: "Watch a run" })).toBeNull(); // hidden

    await user.click(button);
    expect(button.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("link", { name: "Watch a run" })).toBeTruthy();

    await user.keyboard("{Escape}");
    expect(button.getAttribute("aria-expanded")).toBe("false");
  });

  it("closes once a link is picked", async () => {
    render(<MobileMenu links={LINKS} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Menu" }));
    await user.click(screen.getByRole("link", { name: "How it works" }));
    expect(screen.getByRole("button", { name: "Menu" }).getAttribute("aria-expanded")).toBe(
      "false",
    );
  });
});
