// Drives Moodle's own "Tool URL" LTI Advantage registration with the Engage invite URL.
//
// Usage: node register_tool.mjs   (environment below; Playwright is resolved from the frontend
// workspace so no separate install is needed)
//   MOODLE_URL           Moodle wwwroot, e.g. http://localhost:8100
//   MOODLE_ADMIN_USER / MOODLE_ADMIN_PASSWORD
//   INVITE_URL_FILE      file holding the Engage invite URL (kept out of logs)
//   FRONTEND_DIR         path of the frontend directory (for node_modules)
//   ARTIFACT_DIR         where failure screenshots are written
import { readFileSync, mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

const require = createRequire(path.join(process.env.FRONTEND_DIR, "package.json"));
const { chromium } = require("@playwright/test");

const moodle = process.env.MOODLE_URL;
const inviteUrl = readFileSync(process.env.INVITE_URL_FILE, "utf8").trim();
const artifacts = process.env.ARTIFACT_DIR ?? ".";
mkdirSync(artifacts, { recursive: true });

const browser = await chromium.launch();
const page = await (await browser.newContext()).newPage();
page.setDefaultTimeout(30_000);

try {
  // A fresh Moodle occasionally rejects the first login token ("session has timed out"), so retry.
  let loggedIn = false;
  for (let attempt = 1; attempt <= 3 && !loggedIn; attempt += 1) {
    await page.goto(`${moodle}/login/index.php`, { waitUntil: "networkidle" });
    await page.fill("#username", process.env.MOODLE_ADMIN_USER);
    await page.fill("#password", process.env.MOODLE_ADMIN_PASSWORD);
    await Promise.all([page.waitForLoadState("networkidle"), page.click("#loginbtn")]);
    loggedIn = (await page.locator("#loginbtn").count()) === 0;
  }
  if (!loggedIn) {
    throw new Error("Moodle admin login failed three times");
  }

  // Site administration > Plugins > Activity modules > External tool > Manage tools.
  await page.goto(`${moodle}/mod/lti/toolconfigure.php`);
  await page.fill("#tool-url", inviteUrl);
  await page.click("#tool-create-button");

  // A site that already has a tool on Engage's domain asks "update or register as new?".
  // The prompt can render in the page or inside Moodle's registration frame, so look in both.
  const deadline = Date.now() + 15_000;
  let clicked = false;
  while (!clicked && Date.now() < deadline) {
    for (const frame of page.frames()) {
      const button = frame.getByText(/register as a new external tool/i).first();
      if (await button.isVisible().catch(() => false)) {
        await button.click();
        clicked = true;
        break;
      }
    }
    if (!clicked) await page.waitForTimeout(500);
  }

  // Moodle frames Engage's registration page, which posts org.imsglobal.lti.close when done.
  // Moodle then reloads the tool list, where the new tool is listed as pending.
  // The list also holds hidden template cards, so only visible "Pending" text counts. The hard
  // assertion that Engage received the registration lives in engage_finish.py.
  await page.waitForFunction(
    () =>
      [...document.querySelectorAll("#tool-list-container *")].some(
        (el) => el.offsetParent !== null && el.children.length === 0 && /pending/i.test(el.textContent ?? ""),
      ),
    undefined,
    { timeout: 60_000 },
  );
  console.log("registration submitted; Moodle lists the Engage tool as pending");
} catch (error) {
  await page.screenshot({ path: path.join(artifacts, "register-failure.png"), fullPage: true });
  console.error(`registration driver failed: ${error.message}`);
  process.exitCode = 1;
} finally {
  await browser.close();
}
