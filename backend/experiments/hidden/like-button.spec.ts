// Hidden acceptance test for the like-button ticket: the agents never see it.
import { expect, test } from "@playwright/test";

test("the like button counts clicks and resets on reload", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Like (0)" })).toBeVisible();
  await page.getByRole("button", { name: /^Like \(\d+\)$/ }).click();
  await page.getByRole("button", { name: /^Like \(\d+\)$/ }).click();
  await expect(page.getByRole("button", { name: "Like (2)" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: "Like (0)" })).toBeVisible();
});
