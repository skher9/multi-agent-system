// Unit tests for the website's logic and components (the official Next.js Vitest setup,
// as in templates/nextjs-starter). Run: pnpm test
import react from "@vitejs/plugin-react";
import tsconfigPaths from "vite-tsconfig-paths";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [tsconfigPaths(), react()],
  test: { environment: "jsdom" },
});
