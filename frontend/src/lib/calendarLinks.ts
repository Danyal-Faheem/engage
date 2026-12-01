/**
 * Builds the URLs a student uses to subscribe a calendar app to their feed.
 */

/** Subscribe links for one calendar feed. */
export interface CalendarSubscribeLinks {
  /** The feed as `webcal://`, which opens the default calendar app on most devices. */
  webcal: string;
  /** Google Calendar's "add by URL" page for this feed. */
  google: string;
  /** Outlook.com's "add from the web" page for this feed. */
  outlook: string;
}

/**
 * Resolves a feed path from the API against an origin, giving the absolute https URL.
 *
 * @param feedPath - Path such as `/api/v1/me/calendar.ics?token=...`, as the API returns it.
 * @param origin - Origin the app is served from, such as `https://engage.example.edu`.
 * @returns The absolute feed URL.
 */
export function calendarFeedUrl(feedPath: string, origin: string): string {
  return new URL(feedPath, origin).href;
}

/**
 * Builds the webcal, Google Calendar and Outlook subscribe links for a feed.
 *
 * Google receives the webcal form, as `cid`. Outlook receives the https form, because its
 * add-from-web page takes a plain web address. Both are percent-encoded, so the token's `?` and
 * `=` survive as part of the feed address.
 *
 * @param feedUrl - Absolute https URL of the feed, including its token.
 * @returns The three subscribe links.
 */
export function calendarSubscribeLinks(feedUrl: string): CalendarSubscribeLinks {
  const webcal = feedUrl.replace(/^https?:\/\//i, "webcal://");
  return {
    webcal,
    google: `https://calendar.google.com/calendar/r?cid=${encodeURIComponent(webcal)}`,
    outlook: `https://outlook.live.com/calendar/0/addfromweb?url=${encodeURIComponent(
      feedUrl,
    )}&name=Engage`,
  };
}
