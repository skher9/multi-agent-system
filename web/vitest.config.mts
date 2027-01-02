// Unit tests for the website's logic and components (the official Next.js Vitest setup,
// as in templates/nextjs-starter). Run: pnpm test
import { fileURLToPath } from "node:url";

import react from "@vitejs/plugin-react";
import tsconfigPaths from "vite-tsconfig-paths";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [tsconfigPaths(), react()],
  // Next.js resolves `server-only` itself (the package is optional); here it's a no-op
  resolve: {
    alias: { "server-only": fileURLToPath(new URL("./src/test/empty.ts", import.meta.url)) },
  },
  test: { environment: "jsdom", setupFiles: ["./src/test/setup.ts"] },
});
