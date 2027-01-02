import type { MetadataRoute } from "next";

import { SITE_URL } from "@/lib/site";

// The public pages; everything behind the login stays out
const PAGES = ["/", "/runs/sample", "/signup", "/login", "/status", "/privacy", "/terms"];

export default function sitemap(): MetadataRoute.Sitemap {
  return PAGES.map((path) => ({ url: new URL(path, SITE_URL).toString() }));
}
