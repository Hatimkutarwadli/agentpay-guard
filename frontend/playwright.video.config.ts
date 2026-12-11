import { defineConfig } from "@playwright/test";

// Records the ~2-minute demo video (`make demo-video`): the same flow as e2e/demo.spec.ts, slowed
// down, with captions, at 1280×720. Needs `make dev` + `make ui` (dev clock) and GEMINI_API_KEY.
// The .webm is copied to docs/demo/ (gitignored: upload it, e.g. to YouTube, after adding a voice-over).
export default defineConfig({
  testDir: "./e2e-video",
  timeout: 300_000,
  expect: { timeout: 60_000 },
  workers: 1,
  reporter: [["list"]],
  outputDir: "test-results/video",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://127.0.0.1:5173",
    headless: true,
    viewport: { width: 1280, height: 720 },
    video: { mode: "on", size: { width: 1280, height: 720 } },
    launchOptions: { slowMo: 60 },
    actionTimeout: 20_000, // a covered or missing button fails fast instead of hanging
  },
});
