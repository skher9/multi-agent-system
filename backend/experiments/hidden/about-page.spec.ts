// Hidden acceptance test for the about-page ticket: the agents never see it.
import { expect, test } from "@playwright/test";

test("/about shows the heading and a paragraph below it", async ({ page }) => {
  await page.goto("/about");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("About us");
  const paragraph = page.locator("h1 ~ p, h1 ~ * p").filter({ hasText: /\w{3,}/ });
  await expect(paragraph.first()).toBeVisible();
});

test("the home page links to /about", async ({ page }) => {
  await page.goto("/");
  await page.locator('a[href="/about"]').first().click();
  await expect(page).toHaveURL(/\/about$/);
});
