import { afterEach, describe, expect, it, vi } from "vitest";

import { apiToken, clearApiToken } from "@/lib/api/client";

function serveTokens(...tokens: string[]) {
  const fetchMock = vi.fn(async () => Response.json({ token: tokens.shift() }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  clearApiToken();
  vi.unstubAllGlobals();
});

describe("apiToken", () => {
  it("reuses the token until it is cleared", async () => {
    const fetchMock = serveTokens("first", "second");
    expect(await apiToken()).toBe("first");
    expect(await apiToken()).toBe("first");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("fetches a fresh token after sign-out clears it", async () => {
    serveTokens("alice", "bob");
    expect(await apiToken()).toBe("alice");
    clearApiToken(); // what sign-out, sign-in and account delete do
    expect(await apiToken()).toBe("bob");
  });

  it("shares one fetch between calls made together", async () => {
    const fetchMock = serveTokens("only");
    const tokens = await Promise.all([apiToken(), apiToken(), apiToken()]);
    expect(tokens).toEqual(["only", "only", "only"]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("never keeps a token fetched for someone who signed out meanwhile", async () => {
    serveTokens("alice", "bob");
    const inFlight = apiToken();
    clearApiToken();
    expect(await inFlight).toBeNull();
    expect(await apiToken()).toBe("bob");
  });
});
