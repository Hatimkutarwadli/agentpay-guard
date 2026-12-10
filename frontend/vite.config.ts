/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The dev server forwards API paths to the backend, so the browser sees ONE origin:
// no CORS setup to get wrong (DESIGN D6, decision B). 127.0.0.1, not localhost: on this
// laptop localhost can resolve to IPv6, which Docker's port forwarding sometimes drops.
const API = "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: "127.0.0.1", // same reason: "localhost" may bind IPv6 only on Windows
    port: 5173,
    strictPort: true,
    proxy: {
      "/admin": API,
      "/v1": API,
      "/public": API,
      "/health": API,
    },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"], // e2e/ is Playwright's, run separately
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
  },
});
