import { spawnSync } from "node:child_process";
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
 * Direct origin of the Django backend. Django admin is served here, because the Vite dev server
 * does not proxy `/admin`. playwright.config.ts starts the backend on this port.
 */
export const BACKEND_URL = `http://127.0.0.1:${process.env.ENGAGE_BACKEND_PORT || "8002"}`;

/** Client secret of the demo connector. The fake Open edX token endpoint checks the same value. */
export const DEMO_CONNECTOR_SECRET = "fake-connector-secret";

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
    ENGAGE_TEST_FAKE_CANVAS: "1",
    ENGAGE_TEST_FAKE_SSO: "1",
    ENGAGE_DR_ALLOW_PRIVATE_HOSTS: "1",
    FAKE_CANVAS_OAUTH_SECRET: "fake-canvas-oauth-secret",
    FAKE_CANVAS_API_TOKEN: "fake-canvas-api-token",
    FAKE_SSO_OIDC_SECRET: "fake-sso-oidc-secret",
    ENGAGE_DEMO_CONNECTOR_SECRET: DEMO_CONNECTOR_SECRET,
    ENGAGE_SECRETS_KEY: process.env.ENGAGE_E2E_SECRETS_KEY ?? "",
  };
}

/**
 * Runs a Django management command against the e2e database. Standard error is returned after
 * standard output, because the sync logs its failures there even when it exits 0.
 *
 * @param args - Arguments after `manage.py`, such as `engage_sync --once`.
 * @returns Standard output followed by standard error. A non-zero exit throws, so the test fails.
 */
export function runManage(args: string): string {
  const result = spawnSync(
    "uv",
    ["run", "--package", "engage-service", "python", "service/manage.py", ...args.split(" ")],
    { cwd: projectRoot, env: djangoEnv(), encoding: "utf8" },
  );
  const output = `${result.stdout ?? ""}${result.stderr ?? ""}`;
  if (result.status !== 0) {
    throw new Error(`manage.py ${args} exited with ${result.status}:\n${output}`);
  }
  return output;
}

/**
 * Options for `reseedDemoData`.
 *
 * @property untrackedCourse - Seed the demo course discovered but not tracked, with no mirror rows
 *   and no course space. A spec then tracks it and runs the real sync.
 * @property multiContextCourse - Also seed a second mirrored course for multi-context LTI tests.
 * @property badge - Also seed the campus badge class. A spec runs `engage_evaluate_badges` to award it.
 */
export interface ReseedOptions {
  untrackedCourse?: boolean;
  multiContextCourse?: boolean;
  badge?: boolean;
}

/**
 * Resets the throwaway database to the seeded facts. Specs that change state call this, so each
 * one starts from the same data whatever ran before it. Space slugs and ids change on every reset,
 * so specs locate them by name.
 *
 * The reset is Django's own `flush`, not the seed's `--flush`: specs create clubs and events under
 * the demo users, and those rows block the seed from deleting the users. The database is a
 * disposable e2e file, so emptying every table is safe here. The fake roster is reset by the seed.
 *
 * @param options - Seed variant. The default seeds the course already tracked and mirrored.
 */
export function reseedDemoData(options: ReseedOptions = {}): void {
  if (options.untrackedCourse && options.multiContextCourse) {
    throw new Error("The untracked and multi-context course seed variants cannot be combined");
  }
  runManage("flush --noinput");
  const untracked = options.untrackedCourse ? " --untracked-course" : "";
  const multiContext = options.multiContextCourse ? " --multi-context-course" : "";
  const badge = options.badge ? " --with-badge" : "";
  runManage(
    `engage_seed_demo --base-url ${FRONTEND_URL} --backend-url ${FRONTEND_URL}${untracked}${multiContext}${badge}`,
  );
}
