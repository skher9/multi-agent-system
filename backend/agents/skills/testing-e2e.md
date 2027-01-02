---
name: testing-e2e
description: Playwright browser tests in this repo: where they go, how they run, the patterns to follow. Load before writing browser tests (e2e/).
when: template nextjs-starter
---
# Browser tests here (Playwright 1.64)

- Files: `e2e/*.spec.ts`; `import { expect, test } from "@playwright/test"`.
- Run: `run_e2e` (QA only). It builds and starts the production app itself
  (`webServer` in playwright.config.ts): never start a server yourself.
- `baseURL` is set: `await page.goto("/about")`.

## Patterns (follow e2e/home.spec.ts)
- Query by role and accessible name: `page.getByRole("heading", { level: 1 })`,
  `page.getByRole("link", { name: "About" })`, `page.getByRole("button", { name: "Like (0)" })`.
- Assert with auto-waiting matchers: `await expect(locator).toHaveText(...)`,
  `toBeVisible()`, `await expect(page).toHaveURL("/about")`.
- Navigation: `await page.getByRole("link", { name: "About" }).click()` then `toHaveURL`.
- One test per test case saved with plan_cases, named exactly by the case's title.
- Never skip or weaken a test: no test.skip, test.fixme, test.fail or test.only. A test
  that can't pass is a bug to report.
- Never wait with page.waitForTimeout or sleeps: await expect(locator).toBeVisible()
  waits for you.
- Each test starts from page.goto and needs nothing from another test.
- Unit tests (developer) prove each criterion's logic and states in code. Browser tests
  (QA) test the whole feature as a user would: the normal flows, wrong inputs, every
  state, and the pages around it. Don't repeat in one what the other already checks.

## Share setup, don't copy it (checked by running it)
What every test in a file needs goes in `test.beforeEach` / `test.afterEach`, once, as
e2e/home.spec.ts does for crashes: it collects `page.on("pageerror", ...)` before each
test and expects none after. A test added to that file gets this for free; a new file
copies those few lines once, at the top, never into each test.
- The same first steps in several tests (open a page, click a button): put them in
  `test.beforeEach`, or in a small function at the top of the file that the tests call.
- Each test then holds only what it alone does and checks.
