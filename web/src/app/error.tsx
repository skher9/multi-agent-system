"use client"; // error boundaries must be Client Components

import Link from "next/link";
import { useEffect } from "react";

import { Button, ButtonLink } from "@/components/button";
import { Card } from "@/components/ui/card";

/** A page broke while rendering: say so in the site's own look, and offer a retry
 * (Next.js re-fetches and re-renders the page) or a way home. */
export default function PageError({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => {
    console.error(error); // Vercel's logs keep it; the visitor sees only the message below
  }, [error]);

  return (
    <main className="mx-auto w-full max-w-2xl px-4 py-24">
      <Card tone="rose" className="text-center">
        <h1 className="font-display text-5xl leading-tight">Something went wrong</h1>
        <p className="mx-auto mt-3 max-w-md text-muted">
          This page couldn&apos;t load. Try again, and if it keeps happening, check the{" "}
          <Link href="/status" className="font-semibold text-ink underline underline-offset-2">
            status page
          </Link>
          .
        </p>
        <p className="mt-8 flex flex-wrap justify-center gap-3">
          <Button type="button" onClick={retry}>
            Try again
          </Button>
          <ButtonLink href="/" variant="ghost">
            Go home
          </ButtonLink>
        </p>
      </Card>
    </main>
  );
}
