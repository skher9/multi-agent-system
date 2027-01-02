/**
 * Optimistic login check (Next.js auth guide): runs before a protected page and sends
 * visitors with no session cookie straight to /login (coming back here afterwards),
 * instead of loading the page frame first. It only looks for the cookie; the real check
 * is still verifySession() in the page, which asks the database.
 */
import { getSessionCookie } from "better-auth/cookies";
import { NextResponse, type NextRequest } from "next/server";

import { loginHref } from "@/lib/next-path";

export function proxy(request: NextRequest) {
  if (!getSessionCookie(request)) {
    const { pathname, search } = request.nextUrl;
    return NextResponse.redirect(new URL(loginHref(`${pathname}${search}`), request.url));
  }
  return NextResponse.next();
}

export const config = {
  // Live runs too, but not the public sample replay
  matcher: ["/settings/:path*", "/runs", "/runs/((?!sample$).*)"],
};
