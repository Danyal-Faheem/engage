import AxeBuilder from "@axe-core/playwright";
import { type BrowserContext, expect, type Locator, type Page, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { type Persona, signInAs } from "./support/session";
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
 * Visual regression baselines and axe audits for every core screen, at phone and desktop widths,
 * in light and dark.
 */

/**
 * One screen to capture: who views it, how to reach it and what proves it has rendered.
 *
 * @property name - Snapshot base name and test title.
 * @property persona - Seeded user to sign in as, or null for an anonymous visitor.
 * @property open - Navigates to the screen and waits until it is ready to capture.
 * @property mask - Locators for regions that legitimately change between runs.
 */
interface Screen {
  name: string;
  persona: Persona | "Admin" | null;
  open: (page: Page) => Promise<void>;
  mask?: (page: Page) => Locator[];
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
      await expect(page.getByRole("link", { name: /Sign in with Campus edX/i })).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "clubs",
    persona: "Learner",
    open: async (page) => {
      await page.goto("/");
      await expect(page.getByRole("heading", { name: "Clubs", exact: true })).toBeVisible();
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
    // The officer's Updates section with its Post update action. The feed is empty after a
    // reseed, so the baseline does not depend on updates that other specs post.
    name: "club-updates-officer",
    persona: "Officer",
    open: async (page) => {
      await page.goto("/clubs/robotics-society");
      await expect(page.getByRole("heading", { name: "Updates", exact: true })).toBeVisible();
      await expect(page.getByText("No updates yet.", { exact: true })).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "events",
    persona: "Learner",
    open: async (page) => {
      await page.goto("/events");
      await expect(page.getByRole("heading", { name: "Events", exact: true })).toBeVisible();
      await expect(page.getByText("Autonomous Rover Showcase", { exact: true })).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "event-detail-officer",
    persona: "Officer",
    open: async (page) => {
      await openRoverDetail(page);
      await page.getByRole("button", { name: "Officer tools" }).click();
      await expect(page.getByText("482913", { exact: true })).toBeVisible();
      await settle(page);
    },
    // The check-in PIN is a live secret that rotates; never bake it into a baseline.
    mask: (page) => [page.getByText("482913", { exact: true })],
  },
  {
    name: "check-in-modal",
    persona: "Learner",
    open: async (page) => {
      await openRoverDetail(page);
      await page.getByRole("button", { name: "Check in", exact: true }).click();
      await expect(
        page.getByRole("dialog", { name: "Check in to Autonomous Rover Showcase" }),
      ).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "my-activity",
    persona: "Learner",
    open: async (page) => {
      await page.goto("/me");
      await expect(page.getByRole("heading", { name: "My activity", exact: true })).toBeVisible();
      await settle(page);
    },
    // The feed token is random on every seed, so its URL is masked.
    mask: (page) => [page.getByRole("region", { name: "Calendar" }).locator(".font-mono")],
  },
  {
    name: "my-record",
    persona: "Learner",
    open: async (page) => {
      await page.goto("/me/record");
      await expect(
        page.getByRole("heading", { name: "Your involvement record", exact: true }),
      ).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "new-club",
    persona: "Admin",
    open: async (page) => {
      await page.goto("/manage/clubs/new");
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      // The header's Manage menu appears once the staff flags load, after the heading.
      await expect(page.getByRole("button", { name: "Manage", exact: true })).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "new-event",
    persona: "Admin",
    open: async (page) => {
      await page.goto("/manage/events/new");
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await expect(page.getByRole("button", { name: "Manage", exact: true })).toBeVisible();
      await settle(page);
    },
  },
  {
    name: "not-found",
    persona: "Learner",
    open: async (page) => {
      await page.goto("/random-non-existent-page");
      await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
      await settle(page);
    },
  },
];

/** Presets that the neutral baselines do not cover; each gets clubs and event detail. */
const PRESETS = ["openedx", "moodle", "canvas"] as const;
type PresetName = (typeof PRESETS)[number];

/** Screens captured and audited once per preset, as a signed-in learner. */
const PRESET_SCREENS: Screen[] = [
  ...SCREENS.filter((screen) => screen.name === "clubs"),
  {
    name: "event-detail",
    persona: "Learner",
    open: openRoverDetail,
  },
];

/**
 * Switches the page to a preset the way the server would (`data-theme` on `<html>`), then waits
 * until the preset's own font faces have loaded so pixels and metrics are stable.
 *
 * @param page - Page with a screen already open.
 * @param preset - Preset id to apply.
 */
async function applyPreset(page: Page, preset: PresetName): Promise<void> {
  await page.evaluate(async (name) => {
    document.documentElement.setAttribute("data-theme", name);
    const family = getComputedStyle(document.body).fontFamily.split(",")[0]?.trim() ?? "";
    await Promise.all([
      document.fonts.load(`400 16px ${family}`),
      document.fonts.load(`700 16px ${family}`),
    ]);
  }, preset);
  await settle(page);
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
        const context = await deterministicContext(browser, {
          viewport: VIEWPORTS["1280"],
          colorScheme: scheme,
          storageState: screen.persona ? sessions.get(screen.persona) : undefined,
        });
        try {
          const page = await context.newPage();
          await page.clock.setFixedTime(FIXED_NOW);
          await screen.open(page);
          await expectNoSeriousViolations(page, `${screen.name} (${scheme})`);
        } finally {
          await closeContext(context);
        }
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
          try {
            const page = await context.newPage();
            await page.clock.setFixedTime(FIXED_NOW);
            await screen.open(page);
            await expect(page).toHaveScreenshot(`${screen.name}-${viewportName}-${scheme}.png`, {
              animations: "disabled",
              maxDiffPixelRatio: 0.01,
              mask: [...(screen.mask?.(page) ?? []), headerBell(page)],
            });
          } finally {
            await closeContext(context);
          }
        });
      }
    }
  }
});

for (const preset of PRESETS) {
  for (const scheme of SCHEMES) {
    test.describe(`accessibility, ${preset} preset, ${scheme}`, () => {
      for (const screen of PRESET_SCREENS) {
        test(`${screen.name} has no serious axe violations`, async ({ browser }) => {
          const context = await deterministicContext(browser, {
            viewport: VIEWPORTS["1280"],
            colorScheme: scheme,
            storageState: screen.persona ? sessions.get(screen.persona) : undefined,
          });
          try {
            const page = await context.newPage();
            await page.clock.setFixedTime(FIXED_NOW);
            await screen.open(page);
            await applyPreset(page, preset);
            await expectNoSeriousViolations(page, `${screen.name} (${preset}, ${scheme})`);
          } finally {
            await closeContext(context);
          }
        });
      }
    });
  }
}

test.describe("visual regression, presets", () => {
  test.skip(
    ({ browserName }) => browserName !== "chromium",
    "Baselines are captured in Chromium only.",
  );
  test.skip(
    process.platform !== "darwin",
    "Baselines were generated on macOS; fonts and text rendering differ on other platforms.",
  );

  for (const preset of PRESETS) {
    for (const viewportName of Object.keys(VIEWPORTS) as ViewportName[]) {
      for (const screen of PRESET_SCREENS) {
        test(`${screen.name} at ${viewportName} (${preset}, light)`, async ({ browser }) => {
          const context = await deterministicContext(browser, {
            viewport: VIEWPORTS[viewportName],
            colorScheme: "light",
            storageState: screen.persona ? sessions.get(screen.persona) : undefined,
          });
          try {
            const page = await context.newPage();
            await page.clock.setFixedTime(FIXED_NOW);
            await screen.open(page);
            await applyPreset(page, preset);
            await expect(page).toHaveScreenshot(
              `${preset}-${screen.name}-${viewportName}-light.png`,
              { animations: "disabled", maxDiffPixelRatio: 0.01, mask: [headerBell(page)] },
            );
          } finally {
            await closeContext(context);
          }
        });
      }
    }
  }
});
