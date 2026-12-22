import { generateKeyPairSync, randomBytes } from "node:crypto";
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
// One Fernet key per run, shared by the seed (global-setup) and the backend, so the seeded
// check-in PINs and room-code secrets decrypt. Standard base64 with padding, as Fernet requires.
const e2eSecretsKey =
  process.env.ENGAGE_E2E_SECRETS_KEY ??
  randomBytes(32).toString("base64").replace(/\+/g, "-").replace(/\//g, "_");
process.env.ENGAGE_E2E_SECRETS_KEY = e2eSecretsKey;
// One VAPID key pair per run, so the settings page can offer push. The private key only ever reaches
// the backend process environment, and the public key is what a browser subscribes with.
const e2eVapid = (() => {
  const { publicKey, privateKey } = generateKeyPairSync("ec", { namedCurve: "prime256v1" });
  const jwk = publicKey.export({ format: "jwk" });
  const point = Buffer.concat([
    Buffer.from([0x04]),
    Buffer.from(jwk.x ?? "", "base64url"),
    Buffer.from(jwk.y ?? "", "base64url"),
  ]);
  const scalar = Buffer.from(privateKey.export({ format: "jwk" }).d ?? "", "base64url");
  return {
    publicKey: point.toString("base64url"),
    privateKey: Buffer.concat([Buffer.alloc(32 - scalar.length), scalar]).toString("base64url"),
  };
})();
// Event approval is one backend setting for the whole run. It stays "none" unless the approval spec
// is run on purpose, with ENGAGE_E2E_EVENT_APPROVAL=all, because other specs publish live events.
const e2eEventApproval = process.env.ENGAGE_E2E_EVENT_APPROVAL ?? "none";

/**
 * Playwright E2E configuration for Engage frontend.
 * Covers standalone UI workflows, fake OAuth SSO, the test LTI platform (course launches and
 * deep linking) and Open edX / LMS iframe embedding, in Chromium, Firefox and WebKit.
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
    {
      name: "firefox",
      use: { ...devices["Desktop Firefox"] },
    },
    {
      name: "webkit",
      use: { ...devices["Desktop Safari"] },
    },
  ],
  webServer: [
    {
      // The backend is never reused: its environment (fake OAuth, fake LMS, database) must be the
      // one this suite seeds, and a server left over from another run would silently differ.
      command: `DATABASE_URL= ENGAGE_BASE_DIR=${e2eBaseDir} APP_PUBLIC_HOSTS=localhost,127.0.0.1,localhost:5173,127.0.0.1:5173 CSRF_TRUSTED_ORIGINS=http://localhost:5173,http://127.0.0.1:5173,http://localhost:${backendPort},http://127.0.0.1:${backendPort} ENGAGE_PUBLIC_BASE_URL=http://localhost:5173 DJANGO_DEBUG=1 DJANGO_SECRET_KEY=ci-test-key ENGAGE_ALLOW_INSECURE_DEV=1 ENGAGE_TEST_FAKE_OAUTH=1 ENGAGE_TEST_FAKE_LMS=1 ENGAGE_TEST_FAKE_CANVAS=1 ENGAGE_TEST_FAKE_SSO=1 ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1 FAKE_CANVAS_OAUTH_SECRET=fake-canvas-oauth-secret FAKE_CANVAS_API_TOKEN=fake-canvas-api-token FAKE_SSO_OIDC_SECRET=fake-sso-oidc-secret ENGAGE_THROTTLE_AUTH_LOGIN=10000/min ENGAGE_THROTTLE_AUTH_CALLBACK=10000/min ENGAGE_THROTTLE_SAML_ACS=10000/min ENGAGE_THROTTLE_USER=10000/min ENGAGE_THROTTLE_ANON=10000/min ENGAGE_THROTTLE_FEEDBACK=10000/min ENGAGE_THROTTLE_CALENDAR_TOKEN=10000/min ENGAGE_THROTTLE_PUSH_SUBSCRIBE=10000/min ENGAGE_THROTTLE_ATTENDANCE_CORRECTION=10000/min ENGAGE_THROTTLE_COHOST=10000/min ENGAGE_SECRETS_KEY=${e2eSecretsKey} ENGAGE_EVENT_APPROVAL=${e2eEventApproval} ENGAGE_VAPID_PUBLIC_KEY=${e2eVapid.publicKey} ENGAGE_VAPID_PRIVATE_KEY=${e2eVapid.privateKey} ENGAGE_VAPID_SUBJECT=mailto:e2e@example.test uv run --package engage-service python service/manage.py runserver 127.0.0.1:${backendPort}`,
      url: `http://127.0.0.1:${backendPort}/healthz`,
      cwd: "..",
      reuseExistingServer: false,
      timeout: 60 * 1000,
    },
    {
      // Not reused either: this dev server proxies to whichever backend owns port 8002.
      command: "npm run dev",
      url: "http://localhost:5173",
      reuseExistingServer: false,
      timeout: 60 * 1000,
    },
  ],
});
