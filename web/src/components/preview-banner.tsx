import { IS_PREVIEW, SITE_URL } from "@/lib/site";

/** A strip on pull-request preview builds, which have no login (no database or auth
 * keys there), so a reviewer knows where the working site is. */
export function PreviewBanner() {
  if (!IS_PREVIEW) return null;
  return (
    <p className="border-b-[1.5px] border-ink bg-butter px-4 py-2 text-center text-sm text-ink">
      This is a preview build. Logging in works on{" "}
      <a href={SITE_URL} className="font-semibold underline underline-offset-2">
        the live site
      </a>
      .
    </p>
  );
}
