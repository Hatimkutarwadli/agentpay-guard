import { defineConfig } from "@playwright/test";

// The SPEC §3 demo, clicked through the real dashboard in a real browser. Local only (not
// CI): it needs the dev API running (`make dev`, worker + simulated rail + dev clock) and
// the dashboard dev server (`make ui`). Run with `make ui-demo`.
export default defineConfig({
  testDir: "./e2e",
  timeout: 120_000,
  expect: { timeout: 10_000 },
  workers: 1,
  reporter: [["list"]],
  use: {
    // E2E_BASE_URL: run the same specs against the production stack (make prod-up), e.g. http://127.0.0.1
    baseURL: process.env.E2E_BASE_URL ?? "http://127.0.0.1:5173",
    headless: true,
    viewport: { width: 1280, height: 900 },
  },
});
