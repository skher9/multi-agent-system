// Hidden acceptance test for the heading-text ticket: the agents never see it.
import { expect, test } from "@playwright/test";

test("the home heading has the new text and the old one is gone", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Welcome to Agent Playground");
  await expect(page.getByText("Hello from the starter app")).toHaveCount(0);
});
