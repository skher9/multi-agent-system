/**
 * The one place pages check who is logged in (Next.js's "data access layer" pattern).
 * cache() runs it once per request, however many components ask. `next` is the page to
 * come back to after logging in.
 */
import "server-only";

import { headers } from "next/headers";
import { redirect } from "next/navigation";
import { cache } from "react";

import { auth } from "@/lib/auth";
import { loginHref } from "@/lib/next-path";

export const verifySession = cache(async (next: string) => {
  const session = await auth.api.getSession({ headers: await headers() });
  if (!session) {
    redirect(loginHref(next));
  }
  return session;
});
