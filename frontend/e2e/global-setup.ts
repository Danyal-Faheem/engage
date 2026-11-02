import { execSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { djangoEnv, FRONTEND_URL, reseedDemoData } from "./support/demo";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const projectRoot = path.resolve(__dirname, "../..");

/**
 * Playwright global setup hook: executes database migrations and populates demo seed data before
 * running the E2E test suite. Specs that change state reseed through `reseedDemoData`.
 */
export default async function globalSetup() {
  console.log("Preparing test database and seeding demo data...");
  const env = djangoEnv();
  execSync("uv run --package engage-service python service/manage.py migrate --noinput", {
    cwd: projectRoot,
    env,
    stdio: "inherit",
  });
  reseedDemoData();
  console.log(`Seeded demo data for ${FRONTEND_URL}`);
}
