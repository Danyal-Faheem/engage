import AxeBuilder from "@axe-core/playwright";
import {
  type Browser,
  type BrowserContext,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { type Persona, signInAs } from "./support/session";

/*
 * Visual regression baselines and axe audits for every core screen, at phone and desktop widths,
 * in light and dark. The seed places events relative to the real clock, so API timestamps are
 * re-anchored to a fixed instant (see `anchorTimestamps`) and the browser clock is frozen at it.
 */

/** Instant the browser believes it is, and the anchor every API timestamp is moved to. */
const FIXED_NOW = new Date("2026-11-04T12:00:00.000Z");
const ONE_HOUR_MS = 3_600_000;
const ISO_TIMESTAMP = /\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})/g;

const VIEWPORTS = {
  "375": { width: 375, height: 812 },
  "1280": { width: 1280, height: 900 },
} as const;
const SCHEMES = ["light", "dark"] as const;

type ViewportName = keyof typeof VIEWPORTS;

/**
 * One screen to capture: who views it, how to reach it and what proves it has rendered.
 *
 * @property name - Snapshot base name and test title.
 * @property persona - Seeded user to sign in as, or null for an anonymous visitor.
 * @property open - Navigates to the screen and waits until it is ready to capture.
 * @property mask - Locators for regions that legitimately change between runs.
 * @property knownLightViolation - Existing light-mode contrast defect on this screen. The axe test
 *   is then expected to fail (`test.fail`), so it flips red the moment the defect is fixed and the
 *   marker must be removed. The assertion itself is never weakened.
 */
interface Screen {
  name: string;
  persona: Persona | "Admin" | null;
  open: (page: Page) => Promise<void>;
  mask?: (page: Page) => Locator[];
  knownLightViolation?: string;
}

/** Waits for the network to settle so lists and skeletons have resolved. */
async function settle(page: Page): Promise<void> {
  await page.waitForLoadState("networkidle");
  // Dialogs and lists fade in; contrast and pixels are only meaningful once that has finished.
  await page.evaluate(() => Promise.all(document.getAnimations().map((a) => a.finished)));
}

/** Opens the Autonomous Rover Showcase detail page from the events list. */
async function openRoverDetail(page: Page): Promise<void> {
  await page.goto("/events");
  await page.getByText("Autonomous Rover Showcase", { exact: true }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Autonomous Rover Showcase" }),
  ).toBeVisible();
  await settle(page);
}

const SCREENS: Screen[] = [
  {
    name: "login",
    persona: null,
    open: async (page) => {
      await page.goto("/login");
      await expect(page.getByRole("button", { name: /Log in with Campus edX/i })).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "clubs",
    persona: "Learner",
    open: async (page) => {
      await page.goto("/");
      await expect(page.getByRole("heading", { name: "Discover Campus Clubs" })).toBeVisible();
      await expect(page.getByText("Robotics & Autonomous Systems Society").first()).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "club-profile",
    persona: "Learner",
    open: async (page) => {
      await page.goto("/clubs/robotics-society");
      await expect(
        page.getByRole("heading", { name: "Robotics & Autonomous Systems Society" }),
      ).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "events",
    persona: "Learner",
    open: async (page) => {
      await page.goto("/events");
      await expect(page.getByRole("heading", { name: "Campus Events & Activities" })).toBeVisible();
      await expect(page.getByText("Autonomous Rover Showcase", { exact: true })).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "event-detail-officer",
    persona: "Officer",
    open: async (page) => {
      await openRoverDetail(page);
      await expect(page.getByText("Officer Event & Attendance Controls")).toBeVisible();
    },
    // The check-in PIN is a live secret that rotates; never bake it into a baseline.
    mask: (page) => [page.getByText("482913", { exact: true })],
    knownLightViolation:
      "amber-600 seats-left text on white is 3.19:1 (needs 4.5:1); fixed by the token phases.",
  },
  {
    name: "check-in-modal",
    persona: "Learner",
    open: async (page) => {
      await openRoverDetail(page);
      await page.getByRole("button", { name: "Check In", exact: true }).click();
      await expect(page.getByRole("dialog", { name: "Attendance Check-In" })).toBeVisible();
      await settle(page);
    },
    knownLightViolation:
      "amber-600 seats-left (3.19:1) and emerald-500 (3.65:1) text on white; fixed by the token phases.",
  },
  {
    name: "my-activity",
    persona: "Learner",
    open: async (page) => {
      await page.goto("/me");
      await expect(page.getByRole("heading", { name: "My Campus Involvement" })).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "new-club",
    persona: "Admin",
    open: async (page) => {
      await page.goto("/manage/clubs/new");
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "new-event",
    persona: "Admin",
    open: async (page) => {
      await page.goto("/manage/events/new");
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "not-found",
    persona: "Learner",
    open: async (page) => {
      await page.goto("/random-non-existent-page");
      await expect(page.getByRole("heading", { name: "Page Not Found" })).toBeVisible();
      await settle(page);
    },
  },
];

/**
 * Moves every ISO timestamp in a JSON body so its distance from "now" is kept (to the hour) but
 * "now" is `FIXED_NOW`. Rounding to the hour absorbs the minutes between seeding and rendering.
 *
 * @param body - Response body text.
 * @param realNow - The real current time in milliseconds.
 * @returns The body with every timestamp re-anchored.
 */
function anchorTimestamps(body: string, realNow: number): string {
  return body.replace(ISO_TIMESTAMP, (stamp) => {
    const parsed = Date.parse(stamp);
    if (Number.isNaN(parsed)) {
      return stamp;
    }
    const offset = Math.round((parsed - realNow) / ONE_HOUR_MS) * ONE_HOUR_MS;
    return new Date(FIXED_NOW.getTime() + offset).toISOString();
  });
}

/**
 * Orders list results that the server leaves in arbitrary (random UUID) order. The seed gives two
 * events the same start time, so within each run of equal start times the results are sorted by
 * title. The server's own order between different start times is kept.
 *
 * @param body - JSON response body text, already re-anchored.
 * @returns The body with tied results ordered by title, or unchanged when it is not such a list.
 */
function orderTies(body: string): string {
  let parsed: unknown;
  try {
    parsed = JSON.parse(body);
  } catch {
    return body;
  }
  const results = (parsed as { results?: unknown } | null)?.results;
  if (
    !Array.isArray(results) ||
    !results.every((item) => item && typeof item.starts_at === "string")
  ) {
    return body;
  }
  const ordered: { starts_at: string; title?: string }[] = [];
  for (let start = 0; start < results.length; ) {
    let end = start;
    while (end < results.length && results[end].starts_at === results[start].starts_at) {
      end += 1;
    }
    const run = results.slice(start, end);
    run.sort((a, b) => String(a.title ?? "").localeCompare(String(b.title ?? "")));
    ordered.push(...run);
    start = end;
  }
  return JSON.stringify({ ...(parsed as object), results: ordered });
}

/**
 * Creates a deterministic browser context: fixed zone, locale, clock and API timestamps.
 *
 * @param browser - Browser to create the context in.
 * @param options - Viewport, colour scheme and an optional signed-in session.
 * @returns The configured context.
 */
async function deterministicContext(
  browser: Browser,
  options: {
    viewport: { width: number; height: number };
    colorScheme: "light" | "dark";
    storageState?: Awaited<ReturnType<BrowserContext["storageState"]>>;
  },
): Promise<BrowserContext> {
  const context = await browser.newContext({
    baseURL: "http://localhost:5173",
    viewport: options.viewport,
    colorScheme: options.colorScheme,
    reducedMotion: "reduce",
    timezoneId: "UTC",
    locale: "en-US",
    storageState: options.storageState,
  });
  await context.route("**/api/**", async (route) => {
    const response = await route.fetch();
    const type = response.headers()["content-type"] ?? "";
    if (!type.includes("json")) {
      await route.fulfill({ response });
      return;
    }
    const body = orderTies(anchorTimestamps(await response.text(), Date.now()));
    await route.fulfill({ response, body });
  });
  return context;
}

/**
 * Fails when the page has serious or critical WCAG A/AA violations.
 *
 * @param page - Page to scan.
 * @param label - Name used in the failure message.
 */
async function expectNoSeriousViolations(page: Page, label: string): Promise<void> {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  const serious = results.violations.filter(
    (v) => v.impact === "critical" || v.impact === "serious",
  );
  expect(
    serious,
    `Accessibility violations found on ${label}: ${JSON.stringify(serious, null, 2)}`,
  ).toEqual([]);
}

const PERSONAS: (Persona | "Admin")[] = ["Learner", "Officer", "Admin"];
const sessions = new Map<string, Awaited<ReturnType<BrowserContext["storageState"]>>>();

test.describe.configure({ mode: "default" });

test.beforeAll(async ({ browser }) => {
  reseedDemoData();
  for (const persona of PERSONAS) {
    const context = await browser.newContext({ baseURL: "http://localhost:5173" });
    const page = await context.newPage();
    await signInAs(page, persona as Persona, "/");
    sessions.set(persona, await context.storageState());
    await context.close();
  }
});

for (const scheme of SCHEMES) {
  test.describe(`accessibility, ${scheme}`, () => {
    for (const screen of SCREENS) {
      test(`${screen.name} has no serious axe violations`, async ({ browser }) => {
        test.fail(
          scheme === "light" && Boolean(screen.knownLightViolation),
          screen.knownLightViolation,
        );
        const context = await deterministicContext(browser, {
          viewport: VIEWPORTS["1280"],
          colorScheme: scheme,
          storageState: screen.persona ? sessions.get(screen.persona) : undefined,
        });
        const page = await context.newPage();
        await page.clock.setFixedTime(FIXED_NOW);
        await screen.open(page);
        await expectNoSeriousViolations(page, `${screen.name} (${scheme})`);
        await context.close();
      });
    }
  });
}

test.describe("visual regression", () => {
  test.skip(
    ({ browserName }) => browserName !== "chromium",
    "Baselines are captured in Chromium only.",
  );
  test.skip(
    process.platform !== "darwin",
    "Baselines were generated on macOS; fonts and text rendering differ on other platforms.",
  );

  for (const scheme of SCHEMES) {
    for (const viewportName of Object.keys(VIEWPORTS) as ViewportName[]) {
      for (const screen of SCREENS) {
        test(`${screen.name} at ${viewportName} (${scheme})`, async ({ browser }) => {
          const context = await deterministicContext(browser, {
            viewport: VIEWPORTS[viewportName],
            colorScheme: scheme,
            storageState: screen.persona ? sessions.get(screen.persona) : undefined,
          });
          const page = await context.newPage();
          await page.clock.setFixedTime(FIXED_NOW);
          await screen.open(page);
          await expect(page).toHaveScreenshot(`${screen.name}-${viewportName}-${scheme}.png`, {
            animations: "disabled",
            maxDiffPixelRatio: 0.01,
            mask: screen.mask?.(page) ?? [],
          });
          await context.close();
        });
      }
    }
  }
});
