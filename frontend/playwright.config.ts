import { defineConfig, devices } from "@playwright/test";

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
      command:
        "DJANGO_DEBUG=1 DJANGO_SECRET_KEY=ci-test-key ENGAGE_ALLOW_INSECURE_DEV=1 ENGAGE_TEST_FAKE_OAUTH=1 uv run --package engage-service python service/manage.py runserver 127.0.0.1:8000",
      url: "http://127.0.0.1:8000/healthz",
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
