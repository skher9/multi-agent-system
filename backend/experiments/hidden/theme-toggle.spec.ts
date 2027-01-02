// Hidden acceptance test for the theme-toggle ticket: the agents never see it.
import { expect, test } from "@playwright/test";

test("every page has the toggle in the top right", async ({ page }) => {
  for (const path of ["/", "/hidden-no-such-page"]) {
    await page.goto(path);
    const button = page.getByRole("button", { name: "Dark mode" });
    await expect(button).toBeVisible();
    const box = await button.boundingBox();
    const width = page.viewportSize()?.width ?? 0;
    expect(box && box.x + box.width / 2 > width / 2 && box.y < 200).toBeTruthy();
  }
});

test("the toggle switches, says so, and survives a reload", async ({ page }) => {
  await page.goto("/");
  await page.evaluate(() => localStorage.clear());
  await page.reload();
  const html = page.locator("html");
  await page.getByRole("button", { name: "Dark mode" }).click();
  await expect(html).toHaveClass(/\bdark\b/);
  await expect(page.getByRole("button", { name: "Light mode" })).toBeVisible();

  await page.reload();
  await expect(html).toHaveClass(/\bdark\b/);
  await page.getByRole("button", { name: "Light mode" }).click();
  await expect(html).not.toHaveClass(/\bdark\b/);
  await expect(page.getByRole("button", { name: "Dark mode" })).toBeVisible();
});
