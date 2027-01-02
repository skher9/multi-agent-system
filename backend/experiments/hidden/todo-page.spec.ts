// Hidden acceptance test for the todo-page ticket: the agents never see it.
import { expect, type Locator, type Page, test } from "@playwright/test";

async function add(page: Page, text: string) {
  await page.getByRole("textbox").first().fill(text);
  await page.getByRole("button", { name: "Add" }).click();
}

async function struckThrough(item: Locator): Promise<boolean> {
  return item.evaluate((el) => {
    for (let node: Element | null = el; node; node = node.parentElement) {
      if (getComputedStyle(node).textDecorationLine.includes("line-through")) return true;
      if (node.tagName === "LI") break;
    }
    return false;
  });
}

test.beforeEach(async ({ page }) => {
  await page.goto("/todos");
  await page.evaluate(() => localStorage.clear());
  await page.reload();
});

test("an empty list says so, and empty input adds nothing", async ({ page }) => {
  await expect(page.getByRole("textbox").first()).toBeVisible();
  await expect(page.getByText("Nothing to do")).toBeVisible();
  await add(page, "   ");
  await expect(page.getByText("Nothing to do")).toBeVisible();
});

test("add, tick, count, delete, and keep after reload", async ({ page }) => {
  await add(page, "Buy milk");
  await add(page, "Walk dog");
  await expect(page.getByText("Buy milk")).toBeVisible();
  await expect(page.getByText("2 left")).toBeVisible();

  const milk = page.getByRole("listitem").filter({ hasText: "Buy milk" });
  await milk.getByRole("checkbox").check();
  expect(await struckThrough(page.getByText("Buy milk"))).toBe(true);
  await expect(page.getByText("1 left")).toBeVisible();

  await page.reload();
  await expect(page.getByText("Walk dog")).toBeVisible();
  await expect(page.getByText("1 left")).toBeVisible();

  const dog = page.getByRole("listitem").filter({ hasText: "Walk dog" });
  await dog.getByRole("button", { name: "Delete" }).click();
  await expect(page.getByText("Walk dog")).toHaveCount(0);
  await expect(page.getByText("0 left")).toBeVisible();
});
