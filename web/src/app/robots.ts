import type { MetadataRoute } from "next";

import { SITE_URL } from "@/lib/site";

/** Search engines: the public pages only, and nothing at all on preview builds. */
export default function robots(): MetadataRoute.Robots {
  if (process.env.VERCEL_ENV !== "production") {
    return { rules: { userAgent: "*", disallow: "/" } };
  }
  return {
    rules: {
      userAgent: "*",
      allow: ["/", "/runs/sample"],
      disallow: ["/runs", "/settings", "/setup", "/api/"],
    },
    sitemap: `${SITE_URL}/sitemap.xml`,
  };
}
