// @vitest-environment node
import { unstable_doesMiddlewareMatch } from "next/experimental/testing/server";
import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";

import { config, proxy } from "@/proxy";

const guarded = (path: string) =>
  unstable_doesMiddlewareMatch({ config, url: `https://site.test${path}` });

describe("proxy matcher", () => {
  it.each(["/settings", "/settings/account", "/runs", "/runs/KAN-12", "/runs/samples"])(
    "guards %s",
    (path) => expect(guarded(path)).toBe(true),
  );

  it.each(["/", "/login", "/signup", "/runs/sample", "/privacy"])("leaves %s public", (path) =>
    expect(guarded(path)).toBe(false),
  );
});

describe("proxy", () => {
  it("sends a visitor with no session cookie to /login, to come back afterwards", () => {
    const response = proxy(new NextRequest("https://site.test/runs/KAN-2?project=7"));
    expect(response.headers.get("location")).toBe(
      "https://site.test/login?next=%2Fruns%2FKAN-2%3Fproject%3D7",
    );
  });

  it("lets a visitor with a session cookie through", () => {
    const request = new NextRequest("https://site.test/runs", {
      headers: { cookie: "better-auth.session_token=abc" },
    });
    expect(proxy(request).headers.get("location")).toBeNull();
  });
});
