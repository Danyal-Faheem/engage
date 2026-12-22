import type { Browser, BrowserContext, Locator, Page } from "@playwright/test";

/*
 * What the visual specs share: a browser context in which every run renders the same pixels. The
 * seed places events relative to the real clock, so API timestamps are re-anchored to a fixed
 * instant, and each spec freezes the browser clock at it.
 */

/** Instant the browser believes it is, and the anchor every API timestamp is moved to. */
export const FIXED_NOW = new Date("2026-11-04T12:00:00.000Z");
const ONE_HOUR_MS = 3_600_000;
const ISO_TIMESTAMP = /\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})/g;

/** Phone and desktop sizes, by the name that the snapshots use. */
export const VIEWPORTS = {
  "375": { width: 375, height: 812 },
  "1280": { width: 1280, height: 900 },
} as const;
/** Colour schemes that every screen is captured in. */
export const SCHEMES = ["light", "dark"] as const;

/** Name of a size in {@link VIEWPORTS}. */
export type ViewportName = keyof typeof VIEWPORTS;

/** Waits for the network to settle so lists and skeletons have resolved. */
export async function settle(page: Page): Promise<void> {
  await page.waitForLoadState("networkidle");
  // Web fonts swap in after first paint; pixels and metrics are only stable once they have.
  await page.evaluate(() => document.fonts.ready);
  // Dialogs and lists fade in; contrast and pixels are only meaningful once that has finished.
  // A cancelled animation (an unmounted skeleton, say) rejects `finished`; it is gone, so ignore it.
  await page.evaluate(() =>
    Promise.all(document.getAnimations().map((a) => a.finished.catch(() => undefined))),
  );
}

/**
 * The header notification bell. Its "1 new" label depends on whether an unread notice exists when
 * the page renders, which varies with seed timing. The whole button is masked, because the label
 * also moves the icon, so masking only the label would leave a shift in the screenshot.
 *
 * @param page - Page the header is rendered in.
 * @returns A locator for the bell button; it matches nothing for an anonymous visitor.
 */
export function headerBell(page: Page): Locator {
  return page.getByTestId("notification-bell");
}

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
 * Whether an error from a route handler only means the test, page or context is already gone.
 *
 * @param error - Value thrown by `route.fetch` or `route.fulfill`.
 * @returns True for teardown races that are safe to ignore.
 */
function isTeardownError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return /Test ended|has been disposed|Target page, context or browser has been closed|Target closed|Route is already handled/i.test(
    message,
  );
}

/**
 * Closes a deterministic context after letting in-flight route handlers finish, so none of them
 * runs against a torn-down test.
 *
 * @param context - Context created by `deterministicContext`.
 */
export async function closeContext(context: BrowserContext): Promise<void> {
  await context.unrouteAll({ behavior: "wait" }).catch(() => undefined);
  await context.close();
}

/**
 * Creates a deterministic browser context: fixed zone, locale, clock and API timestamps.
 *
 * @param browser - Browser to create the context in.
 * @param options - Viewport, colour scheme and an optional signed-in session.
 * @returns The configured context.
 */
export async function deterministicContext(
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
    // A handler can outlive its test (the page navigates away or the context closes while
    // `route.fetch` is in flight). Playwright then rejects with "Test ended" or "Response has been
    // disposed"; those are expected at teardown and must not fail the test. A genuine network
    // error falls back to the unmodified request so the page still gets its data.
    try {
      const response = await route.fetch();
      const type = response.headers()["content-type"] ?? "";
      if (!type.includes("json")) {
        await route.fulfill({ response });
        return;
      }
      const body = orderTies(anchorTimestamps(await response.text(), Date.now()));
      await route.fulfill({ response, body });
    } catch (error) {
      if (isTeardownError(error)) {
        return;
      }
      await route.continue().catch(() => undefined);
    }
  });
  return context;
}
