import { type ExecSyncOptions, execSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const supportDir = path.dirname(fileURLToPath(import.meta.url));
const projectRoot = path.resolve(supportDir, "../../..");

/**
 * Origin the browser uses for the app and its proxied backend. The demo seed registers the test
 * LTI platform under this origin, so launches and deep-link returns can reach it from the browser.
 */
export const FRONTEND_URL = process.env.ENGAGE_FRONTEND_URL || "http://localhost:5173";

/**
 * Environment for every Django command that the e2e suite runs against its throwaway database.
 *
 * DATABASE_URL is blanked so a developer's exported Postgres URL can never receive `--flush`.
 *
 * @returns The child-process environment for `uv run ... manage.py`.
 */
export function djangoEnv(): NodeJS.ProcessEnv {
  const e2eBaseDir = process.env.ENGAGE_E2E_BASE_DIR;
  if (!e2eBaseDir) {
    throw new Error("ENGAGE_E2E_BASE_DIR is unset; run e2e through playwright.config.ts");
  }
  return {
    ...process.env,
    DATABASE_URL: "",
    ENGAGE_BASE_DIR: e2eBaseDir,
    DJANGO_DEBUG: "1",
    DJANGO_SECRET_KEY: "ci-test-key",
    ENGAGE_ALLOW_INSECURE_DEV: "1",
    ENGAGE_TEST_FAKE_OAUTH: "1",
    ENGAGE_TEST_FAKE_LMS: "1",
  };
}

/**
 * Resets the throwaway database to the seeded facts. Specs that change state call this, so each
 * one starts from the same data whatever ran before it. Space slugs and ids change on every reset,
 * so specs locate them by name.
 *
 * The reset is Django's own `flush`, not the seed's `--flush`: specs create clubs and events under
 * the demo users, and those rows block the seed from deleting the users. The database is a
 * disposable e2e file, so emptying every table is safe here.
 */
export function reseedDemoData(): void {
  const options: ExecSyncOptions = {
    cwd: projectRoot,
    env: djangoEnv(),
    stdio: ["ignore", "pipe", "pipe"],
  };
  execSync("uv run --package engage-service python service/manage.py flush --noinput", options);
  execSync(
    `uv run --package engage-service python service/manage.py engage_seed_demo --backend-url ${FRONTEND_URL}`,
    options,
  );
}
