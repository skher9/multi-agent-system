// Hidden acceptance test for the footer ticket: the agents never see it.
import { expect, test } from "@playwright/test";

// The home page, and a page nobody wrote: the shared layout gives both the footer
for (const path of ["/", "/hidden-no-such-page"]) {
  test(`${path} shows the footer with a Home link`, async ({ page }) => {
    await page.goto(path);
    const footer = page.locator("footer");
    await expect(footer).toContainText("© 2026 Agent Playground");
    await expect(footer.getByRole("link", { name: "Home" })).toHaveAttribute("href", "/");
  });
}
