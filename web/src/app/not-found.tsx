import type { Metadata } from "next";

import { ButtonLink, SiteFooter, SiteNav } from "@/components/site";
import { Card } from "@/components/ui/card";

export const metadata: Metadata = { title: "Page not found" };

/** Any address with no page: the site's own frame, and two ways on. */
export default function NotFound() {
  return (
    <>
      <SiteNav />
      <main className="mx-auto w-full max-w-2xl px-4 py-24">
        <Card tone="butter" className="text-center">
          <h1 className="font-display text-5xl leading-tight">Page not found</h1>
          <p className="mx-auto mt-3 max-w-md text-muted">
            This address doesn&apos;t lead anywhere. It may have moved, or the link has a typo.
          </p>
          <p className="mt-8 flex flex-wrap justify-center gap-3">
            <ButtonLink href="/">Go home</ButtonLink>
            <ButtonLink href="/runs/sample" variant="ghost">
              Watch a real run
            </ButtonLink>
          </p>
        </Card>
      </main>
      <SiteFooter />
    </>
  );
}
