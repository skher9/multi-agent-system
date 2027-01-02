/** Where the site lives. Vercel names the production domain on every build (previews
 * included); the live address is the fallback for local builds. */
export const SITE_URL = `https://${process.env.VERCEL_PROJECT_PRODUCTION_URL ?? "agent-dev-team-jade.vercel.app"}`;

/** A pull request's preview build: login is off there (no database or auth keys). */
export const IS_PREVIEW = process.env.VERCEL_ENV === "preview";

export const SITE_NAME = "Agent Dev Team";
export const SITE_DESCRIPTION =
  "An AI dev team that turns Jira tickets into tested, reviewed GitHub PRs.";
