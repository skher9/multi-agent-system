// Hidden acceptance test for the contact-api ticket: the agents never see it.
import { expect, type Page, test } from "@playwright/test";

function field(page: Page, name: string) {
  return page
    .locator(`[name="${name}"], #${name}`)
    .or(page.getByLabel(new RegExp(name, "i")))
    .first();
}

async function fill(page: Page) {
  await field(page, "name").fill("Ada");
  await field(page, "email").fill("ada@example.com");
  await field(page, "message").fill("Hello there");
}

test("/contact shows the three fields and a Send button", async ({ page }) => {
  await page.goto("/contact");
  for (const name of ["name", "email", "message"]) await expect(field(page, name)).toBeVisible();
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
});

test("POST /api/contact needs an email", async ({ request }) => {
  for (const data of [{ name: "Ada", message: "Hi" }, { name: "Ada", email: "", message: "Hi" }]) {
    const response = await request.post("/api/contact", { data });
    expect(response.status()).toBe(400);
    expect(await response.json()).toEqual({ error: "Email is required" });
  }
});

test("POST /api/contact accepts a valid message", async ({ request }) => {
  const data = { name: "Ada", email: "ada@example.com", message: "Hi" };
  const response = await request.post("/api/contact", { data });
  expect(response.status()).toBe(200);
  expect(await response.json()).toEqual({ ok: true });
});

test("a successful send thanks the user instead of the form", async ({ page }) => {
  await page.goto("/contact");
  const sent = page.waitForRequest(
    (r) => r.url().endsWith("/api/contact") && r.method() === "POST",
  );
  await fill(page);
  await page.getByRole("button", { name: "Send" }).click();
  expect((await sent).postDataJSON()).toMatchObject({ email: "ada@example.com" });
  await expect(page.getByText("Thanks, we'll be in touch")).toBeVisible();
  await expect(page.getByRole("button", { name: "Send" })).toHaveCount(0);
});

test("a 400 shows the error and keeps the form", async ({ page }) => {
  await page.route("**/api/contact", (route) =>
    route.fulfill({ status: 400, json: { error: "Email is required" } }),
  );
  await page.goto("/contact");
  await fill(page);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Email is required")).toBeVisible();
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
});
