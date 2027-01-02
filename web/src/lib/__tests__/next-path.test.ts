import { describe, expect, it } from "vitest";

import { loginHref, safeNext } from "@/lib/next-path";

describe("safeNext", () => {
  it.each(["/runs/KAN-1?project=2", "/settings#project", "/"])("keeps the page %s", (path) =>
    expect(safeNext(path)).toBe(path),
  );

  it.each([
    null,
    undefined,
    "",
    "runs",
    "https://evil.com",
    "//evil.com",
    "/\\evil.com",
    "/\t/evil.com", // browsers drop the tab: "//evil.com"
    "/\n/evil.com",
    "%2F%2Fevil.com",
    "javascript:alert(1)",
  ])("sends %j to /runs instead", (value) => expect(safeNext(value)).toBe("/runs"));

  it("keeps an encoded slash as part of the path, on this site", () =>
    expect(safeNext("/%2F%2Fevil.com")).toBe("/%2F%2Fevil.com"));
});

describe("loginHref", () => {
  it("encodes the page to come back to", () =>
    expect(loginHref("/runs/KAN-1?project=2")).toBe("/login?next=%2Fruns%2FKAN-1%3Fproject%3D2"));
});
