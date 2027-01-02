import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
  cleanup();
});

/** The module, loaded fresh under these Vercel variables (lib/site.ts reads them once). */
async function load<T>(module: () => Promise<T>, env: Record<string, string>): Promise<T> {
  for (const [key, value] of Object.entries(env)) vi.stubEnv(key, value);
  return module();
}

const robotsFile = () => import("@/app/robots");
const sitemapFile = () => import("@/app/sitemap");
const bannerFile = () => import("@/components/preview-banner");

const PRODUCTION = { VERCEL_ENV: "production", VERCEL_PROJECT_PRODUCTION_URL: "site.test" };
const PREVIEW = { VERCEL_ENV: "preview", VERCEL_PROJECT_PRODUCTION_URL: "site.test" };

describe("robots.txt", () => {
  it("lets search engines read the public pages, not the logged-in ones", async () => {
    const { default: robots } = await load(robotsFile, PRODUCTION);
    expect(robots()).toEqual({
      rules: {
        userAgent: "*",
        allow: ["/", "/runs/sample"],
        disallow: ["/runs", "/settings", "/setup", "/api/"],
      },
      sitemap: "https://site.test/sitemap.xml",
    });
  });

  it("keeps preview builds out of search entirely", async () => {
    const { default: robots } = await load(robotsFile, PREVIEW);
    expect(robots()).toEqual({ rules: { userAgent: "*", disallow: "/" } });
  });
});

describe("sitemap", () => {
  it("lists the public pages as full addresses", async () => {
    const { default: sitemap } = await load(sitemapFile, PRODUCTION);
    const urls = sitemap().map((entry) => entry.url);
    expect(urls).toContain("https://site.test/");
    expect(urls).toContain("https://site.test/runs/sample");
    expect(urls.some((url) => url.includes("/settings"))).toBe(false);
  });
});

describe("PreviewBanner", () => {
  it("points preview visitors to the live site", async () => {
    const { PreviewBanner } = await load(bannerFile, PREVIEW);
    render(<PreviewBanner />);
    expect(screen.getByText(/This is a preview build/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "the live site" }).getAttribute("href")).toBe(
      "https://site.test",
    );
  });

  it("shows nothing on the live site", async () => {
    const { PreviewBanner } = await load(bannerFile, PRODUCTION);
    const { container } = render(<PreviewBanner />);
    expect(container.innerHTML).toBe("");
  });
});
