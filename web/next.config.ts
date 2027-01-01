import type { NextConfig } from "next";

const isDev = process.env.NODE_ENV === "development";

// The browser talks to our Python API, nothing else.
const apiOrigin = process.env.NEXT_PUBLIC_API_URL
  ? new URL(process.env.NEXT_PUBLIC_API_URL).origin
  : "http://localhost:8000";

// Content Security Policy: which sources the browser may load from. Pages, scripts and
// fonts are same-origin (next/font self-hosts fonts). Scripts keep 'unsafe-inline' because
// nonces need every page rendered per request, which rules out Partial Prerendering
// (Next.js CSP guide, "Without Nonces"). React escapes rendered text, and we never use
// dangerouslySetInnerHTML, so inline-script injection has no way in.
const csp = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' blob: data:",
  "font-src 'self'",
  // QA's recordings of the browser tests: the API (/recordings) redirects to a short-lived
  // link on R2, and CSP checks the redirect's target too
  `media-src 'self' ${apiOrigin} https://*.r2.cloudflarestorage.com`,
  `connect-src 'self' ${apiOrigin}`,
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'", // no one may put our pages in a frame (clickjacking)
  "upgrade-insecure-requests",
].join("; ");

const securityHeaders = [
  { key: "Content-Security-Policy", value: csp },
  // HTTPS only, for two years, subdomains included
  { key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains; preload" },
  { key: "X-Frame-Options", value: "DENY" }, // older browsers' frame-ancestors
  { key: "X-Content-Type-Options", value: "nosniff" }, // don't guess file types
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  {
    key: "Permissions-Policy",
    value: "camera=(), microphone=(), geolocation=(), browsing-topics=()",
  },
];

const nextConfig: NextConfig = {
  /* config options here */
  cacheComponents: true,
  partialPrefetching: true,
  poweredByHeader: false, // don't advertise the framework
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  // The old app home: "Dashboard" is now the public page; your runs live at /runs
  async redirects() {
    return [{ source: "/dashboard", destination: "/", permanent: false }];
  },
  async headers() {
    return [{ source: "/(.*)", headers: securityHeaders }];
  },
};

export default nextConfig;
