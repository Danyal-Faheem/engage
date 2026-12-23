import { type BrowserContext, expect, type Page, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import {
  applyImport,
  checkRows,
  FILES,
  runWorker,
  seedCampusOidc,
  uploadFile,
} from "./support/imports";
import { signInAs } from "./support/session";
import {
  closeContext,
  deterministicContext,
  FIXED_NOW,
  headerBell,
  SCHEMES,
  settle,
  VIEWPORTS,
  type ViewportName,
} from "./support/visual";

/*
 * Visual baselines of the import pages, at phone and desktop widths, in light and dark. They have
 * their own spec, because imported clubs would change the baselines of the other screens.
 */

/** Address of each import, by the step it is left at. */
const paths = { mapping: "", review: "", applied: "" };
let session: Awaited<ReturnType<BrowserContext["storageState"]>>;

/** One page to capture. */
interface Screen {
  name: string;
  open: (page: Page) => Promise<void>;
}

const SCREENS: Screen[] = [
  {
    name: "import-list",
    open: async (page) => {
      await page.goto("/manage/import");
      await expect(page.getByText("1 officer seat waits for approval")).toBeVisible();
      await expect(page.getByRole("list", { name: "Imports" })).toBeVisible();
    },
  },
  {
    name: "import-upload",
    open: async (page) => {
      await page.goto("/manage/import/new");
      await page.getByRole("radio", { name: /People/ }).check();
      await expect(page.getByLabel("Sign-in", { exact: true })).toBeVisible();
    },
  },
  {
    name: "import-mapping",
    open: async (page) => {
      await page.goto(paths.mapping);
      await page.getByRole("button", { name: "Check the rows" }).click();
      await expect(page.getByRole("alert")).toContainText("Fix 2 fields to continue");
    },
  },
  {
    name: "import-review",
    open: async (page) => {
      await page.goto(paths.review);
      await expect(page.getByRole("list", { name: "Rows of the file" })).toBeVisible();
      await page.getByLabel("Show", { exact: true }).selectOption("");
      await page.getByText("Row 2", { exact: true }).click();
    },
  },
  {
    name: "import-applied",
    open: async (page) => {
      await page.goto(paths.applied);
      await page.getByRole("checkbox", { name: /Amara Obi/ }).check();
      await expect(page.getByRole("list", { name: "Rows of the file" })).toBeVisible();
    },
  },
];

test.describe("import pages", () => {
  test.skip(
    ({ browserName }) => browserName !== "chromium",
    "Baselines are captured in Chromium only.",
  );
  test.skip(
    process.platform !== "darwin",
    "Baselines were generated on macOS; fonts and text rendering differ on other platforms.",
  );

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(180_000);
    reseedDemoData();
    seedCampusOidc();
    const context = await browser.newContext({ baseURL: "http://localhost:5173" });
    const page = await context.newPage();
    await signInAs(page, "Admin", "/");
    session = await context.storageState();

    for (const kind of ["clubs", "people", "memberships"] as const) {
      await page.goto("/manage/import/new");
      await uploadFile(page, kind);
      await checkRows(page);
      await applyImport(page, "Nobody gets a message.");
    }
    paths.applied = new URL(page.url()).pathname;

    await page.goto("/manage/import/new");
    await uploadFile(page, "clubs", [
      ...FILES.clubs.map((line) => line.replace("Casual games", "Chess")),
      "club-103,,arts_media,,listed,2015",
      "club-104,Hiking Club,outdoors,,listed,2015",
      "club-105,Choir,arts_media,,unlisted,2019",
    ]);
    await checkRows(page);
    paths.review = new URL(page.url()).pathname;

    await page.goto("/manage/import/new");
    await uploadFile(page, "people", [
      "Student number,Login,display_name,email_hint,Year of study",
      "S-0004,sso-invented-2004,Chen Wei,,2",
    ]);
    runWorker();
    await expect(page.getByRole("heading", { name: "Choose the columns" })).toBeVisible();
    paths.mapping = new URL(page.url()).pathname;
    await context.close();
  });

  test.afterAll(() => {
    reseedDemoData();
  });

  for (const scheme of SCHEMES) {
    for (const viewportName of Object.keys(VIEWPORTS) as ViewportName[]) {
      for (const screen of SCREENS) {
        test(`${screen.name} at ${viewportName} (${scheme})`, async ({ browser }) => {
          const context = await deterministicContext(browser, {
            viewport: VIEWPORTS[viewportName],
            colorScheme: scheme,
            storageState: session,
          });
          try {
            const page = await context.newPage();
            await page.clock.setFixedTime(FIXED_NOW);
            await screen.open(page);
            // The page can still grow until its requests and fonts are in.
            await settle(page);
            // As tall as the page, so nothing scrolls under the header or a sticky footer.
            const height = await page.evaluate(() => document.documentElement.scrollHeight);
            await page.setViewportSize({ width: VIEWPORTS[viewportName].width, height });
            await settle(page);
            await expect(page).toHaveScreenshot(`${screen.name}-${viewportName}-${scheme}.png`, {
              animations: "disabled",
              maxDiffPixelRatio: 0.01,
              mask: [headerBell(page)],
            });
          } finally {
            await closeContext(context);
          }
        });
      }
    }
  }
});
