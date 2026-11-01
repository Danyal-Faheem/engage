import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { defineConfig, devices } from "@playwright/test";

const backendPort = process.env.ENGAGE_BACKEND_PORT || "8002";
// Throwaway SQLite data dir for the e2e backend. global-setup runs `engage_seed_demo --flush`
// against it, so it must never resolve to service/db.sqlite3 or a developer's DATABASE_URL.
const e2eBaseDir =
  process.env.ENGAGE_E2E_BASE_DIR ?? fs.mkdtempSync(path.join(os.tmpdir(), "engage-e2e-"));
process.env.ENGAGE_E2E_BASE_DIR = e2eBaseDir;

/**
 * Playwright E2E configuration for Engage frontend.
 * Tests standalone UI workflows, fake OAuth SSO, and Open edX / LMS iframe embedding.
 */
export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: 1,
  reporter: [["list"], ["html", { open: "never", outputFolder: "playwright-report" }]],
  globalSetup: "./e2e/global-setup.ts",
  use: {
    baseURL: "http://localhost:5173",
    trace: "on-first-retry",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: [
    {
      command: `DATABASE_URL= ENGAGE_BASE_DIR=${e2eBaseDir} APP_PUBLIC_HOSTS=localhost,127.0.0.1,localhost:5173,127.0.0.1:5173 CSRF_TRUSTED_ORIGINS=http://localhost:5173,http://127.0.0.1:5173,http://localhost:${backendPort},http://127.0.0.1:${backendPort} DJANGO_DEBUG=1 DJANGO_SECRET_KEY=ci-test-key ENGAGE_ALLOW_INSECURE_DEV=1 ENGAGE_TEST_FAKE_OAUTH=1 uv run --package engage-service python service/manage.py runserver 127.0.0.1:${backendPort}`,
      url: `http://127.0.0.1:${backendPort}/healthz`,
      cwd: "..",
      reuseExistingServer: !process.env.CI,
      timeout: 60 * 1000,
    },
    {
      command: "npm run dev",
      url: "http://localhost:5173",
      reuseExistingServer: !process.env.CI,
      timeout: 60 * 1000,
    },
  ],
});
