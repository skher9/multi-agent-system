// Hidden acceptance test for the health-api ticket: the agents never see it.
import { expect, test } from "@playwright/test";

test("GET /api/health is ok, JSON, and never cached", async ({ request }) => {
  const response = await request.get("/api/health");
  expect(response.status()).toBe(200);
  expect(await response.json()).toEqual({ status: "ok" });
  expect(response.headers()["cache-control"]).toContain("no-store");
});
