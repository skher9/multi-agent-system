"use client";

import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";

import { loginHref } from "@/lib/next-path";

/** Said when the API stops accepting the login (it expired, or was logged out elsewhere):
 * a way back in that returns to this same page. */
export function LoginExpired() {
  const pathname = usePathname();
  const query = useSearchParams().toString();
  return (
    <p role="alert" className="text-sm text-bad">
      Your login expired.{" "}
      <Link
        href={loginHref(query ? `${pathname}?${query}` : pathname)}
        className="font-semibold underline underline-offset-2"
      >
        Log in again
      </Link>
    </p>
  );
}
