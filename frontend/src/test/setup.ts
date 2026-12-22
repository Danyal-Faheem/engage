/**
 * Setup for component tests: DOM matchers, unmounting between tests, and the two browser features
 * jsdom lacks that shared components need. Anything that depends on real layout, media queries or
 * pointer capture (such as dragging a sheet) belongs in Playwright.
 */

import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(cleanup);

// jsdom has no matchMedia. No query matches, so components render their wide-screen variant.
window.matchMedia = (query) => ({
  matches: false,
  media: query,
  onchange: null,
  addEventListener: () => {},
  removeEventListener: () => {},
  addListener: () => {},
  removeListener: () => {},
  dispatchEvent: () => false,
});

// jsdom has no layout: offsetParent is always null, which Modal's focus trap reads as "hidden", so
// Tab would do nothing. Report every attached element as laid out, even one hidden with CSS.
Object.defineProperty(HTMLElement.prototype, "offsetParent", {
  configurable: true,
  get(this: HTMLElement): Element | null {
    return this.parentElement;
  },
});
