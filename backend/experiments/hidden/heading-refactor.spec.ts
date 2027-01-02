// Hidden acceptance test for the heading-refactor ticket: the agents never see it.
// What users see must not change; the component itself is for the reviewer to judge.
import { expect, test } from "@playwright/test";

test("the home heading reads and looks as before", async ({ page }) => {
  await page.goto("/");
  const heading = page.getByRole("heading", { level: 1 });
  await expect(heading).toHaveText("Hello from the starter app");
  await expect(heading).toHaveClass(/\btext-2xl\b/);
  await expect(heading).toHaveClass(/\bfont-semibold\b/);
});
