import { execSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const projectRoot = path.resolve(__dirname, "../..");

/**
 * Playwright global setup hook: executes database migrations and populates
 * demo seed data before running the E2E test suite.
 */
export default async function globalSetup() {
  console.log("Preparing test database and seeding demo data...");
  const e2eBaseDir = process.env.ENGAGE_E2E_BASE_DIR;
  if (!e2eBaseDir) {
    throw new Error("ENGAGE_E2E_BASE_DIR is unset; run e2e through playwright.config.ts");
  }
  // Blank DATABASE_URL so a developer's exported Postgres URL can never receive --flush.
  const env = {
    ...process.env,
    DATABASE_URL: "",
    ENGAGE_BASE_DIR: e2eBaseDir,
    DJANGO_DEBUG: "1",
    DJANGO_SECRET_KEY: "ci-test-key",
    ENGAGE_ALLOW_INSECURE_DEV: "1",
    ENGAGE_TEST_FAKE_OAUTH: "1",
  };

  execSync("uv run --package engage-service python service/manage.py migrate --noinput", {
    cwd: projectRoot,
    env,
    stdio: "inherit",
  });

  const backendUrl = process.env.ENGAGE_FRONTEND_URL || "http://localhost:5173";
  execSync(
    `uv run --package engage-service python service/manage.py engage_seed_demo --flush --backend-url ${backendUrl}`,
    {
      cwd: projectRoot,
      env,
      stdio: "inherit",
    },
  );
}
