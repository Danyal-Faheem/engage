// Drives the local_engage "Connect to Engage" page as the Moodle admin (headless Chromium).
//
// WIZARD_STEP: connect (paste the invite, press Connect, wait for the registration to finish),
// finish_pending (press Finish setup before approval and expect "waiting for approval"),
// finish (press Check again after approval and expect "Connected").
// Environment: FRONTEND_DIR, MOODLE_URL, MOODLE_ADMIN_USER, MOODLE_ADMIN_PASSWORD, ARTIFACT_DIR,
// INVITE_URL_FILE (connect only; the invite is a secret, so it is read from a file).
import { readFileSync, mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

const require = createRequire(path.join(process.env.FRONTEND_DIR, "package.json"));
const { chromium } = require("@playwright/test");

const moodle = process.env.MOODLE_URL;
const step = process.env.WIZARD_STEP;
const artifacts = process.env.ARTIFACT_DIR ?? ".";
mkdirSync(artifacts, { recursive: true });

const browser = await chromium.launch();
const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
page.setDefaultTimeout(90_000); // a cold Moodle 5.x builds its caches on the first page loads
const shot = (name) => page.screenshot({ path: path.join(artifacts, `wizard-${name}.png`), fullPage: true });
const pageUrl = `${moodle}/local/engage/connect.php`;
const bodyText = () => page.locator("#region-main").innerText();

try {
  let loggedIn = false;
  for (let attempt = 1; attempt <= 3 && !loggedIn; attempt += 1) {
    await page.goto(`${moodle}/login/index.php`, { waitUntil: "networkidle" });
    await page.fill("#username", process.env.MOODLE_ADMIN_USER);
    await page.fill("#password", process.env.MOODLE_ADMIN_PASSWORD);
    await Promise.all([page.waitForLoadState("networkidle"), page.click("#loginbtn")]);
    loggedIn = (await page.locator("#loginbtn").count()) === 0;
  }
  if (!loggedIn) throw new Error("Moodle admin login failed three times");
  await page.goto(pageUrl, { waitUntil: "networkidle" });

  if (step === "connect") {
    await shot("1-not-configured");
    await page.fill("#local-engage-inviteurl", readFileSync(process.env.INVITE_URL_FILE, "utf8").trim());
    await page.click("input[type=submit][value=Connect]");
    await page.waitForSelector("#local-engage-registration");
    // Engage's registration page posts org.imsglobal.lti.close; the page then reloads itself.
    await page.waitForSelector("input[type=submit][value='Finish setup']", { timeout: 90_000 });
    await shot("2-registered");
    console.log("registration submitted; the page offers Finish setup");
  } else if (step === "finish_pending") {
    await page.click("input[type=submit][value='Finish setup']");
    await page.waitForLoadState("networkidle");
    await shot("3-waiting-for-approval");
    if (!/waiting for.*approval|not approved/i.test(await bodyText())) {
      throw new Error("expected a waiting-for-approval message");
    }
    console.log("before approval the page reports waiting for approval");
  } else if (step === "finish") {
    await page.click("input[type=submit][value='Check again']");
    await page.waitForLoadState("networkidle");
    await shot("4-connected");
    if (!/Connected\./.test(await bodyText())) throw new Error("the page does not show Connected");
    console.log("the page shows Connected");
  } else {
    throw new Error(`unknown WIZARD_STEP ${step}`);
  }
} catch (error) {
  await shot(`failure-${step}`);
  console.error(`wizard driver failed (${step}): ${error.message}`);
  process.exitCode = 1;
} finally {
  await browser.close();
}
