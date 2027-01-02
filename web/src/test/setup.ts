// jsdom has no matchMedia: answer every media query with "no match" (e.g. no request for
// reduced motion). Set directly, not stubbed, so a test's vi.stubGlobal can replace it and
// vi.unstubAllGlobals brings this one back.
if (typeof window !== "undefined" && !window.matchMedia) {
  window.matchMedia = (query: string) =>
    ({
      matches: false,
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }) as unknown as MediaQueryList;
}
