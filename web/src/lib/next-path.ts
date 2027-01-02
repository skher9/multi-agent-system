/** Where to go after logging in: the page someone was on when the login was needed. */

const HOME = "/runs";
const BASE = "https://site.invalid"; // any origin: only same-origin paths survive

/** A `?next=` value, kept only if it stays on this site; anything else goes to /runs.
 * Parsing (not a prefix check) catches tricks like "//evil.com" or "/\t/evil.com",
 * which browsers read as another site. */
export function safeNext(value: string | null | undefined): string {
  if (!value?.startsWith("/")) return HOME;
  const url = new URL(value, BASE);
  return url.origin === BASE ? `${url.pathname}${url.search}${url.hash}` : HOME;
}

/** The login page, coming back to `next` afterwards. */
export function loginHref(next: string): string {
  return `/login?next=${encodeURIComponent(next)}`;
}
