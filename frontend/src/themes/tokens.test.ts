import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { contrastRatio, TEXT_CONTRAST, UI_CONTRAST } from "../lib/theme";

/** Reads a stylesheet that sits next to `src/index.css`. */
function read(relative: string): string {
  return readFileSync(new URL(`../${relative}`, import.meta.url), "utf8");
}

/** Extracts `--name: #rrggbb;` declarations (colour tokens only) from a CSS block. */
function hexTokens(css: string): Record<string, string> {
  const tokens: Record<string, string> = {};
  for (const match of css.matchAll(/--color-([a-z-]+):\s*(#[0-9a-fA-F]{6})\s*;/g)) {
    const [, name, value] = match;
    if (name && value) tokens[name] = value;
  }
  return tokens;
}

/** Returns the text between the first `{` after `start` and its matching `}`. */
function block(css: string, start: string): string {
  const open = css.indexOf("{", css.indexOf(start));
  let depth = 0;
  for (let i = open; i < css.length; i++) {
    if (css[i] === "{") depth++;
    if (css[i] === "}" && --depth === 0) return css.slice(open + 1, i);
  }
  throw new Error(`Unterminated block after "${start}"`);
}

const indexCss = read("index.css");
const light = hexTokens(block(indexCss, "@theme static"));
const dark = { ...light, ...hexTokens(block(indexCss, "@media (prefers-color-scheme: dark)")) };

/** Foreground and background token names that carry text and must reach 4.5:1. */
const TEXT_PAIRS: ReadonlyArray<[string, string]> = [
  ["text", "surface"],
  ["text", "surface-raised"],
  ["text", "surface-subtle"],
  ["text", "surface-tint"],
  ["muted", "surface"],
  ["muted", "surface-raised"],
  ["muted", "surface-subtle"],
  ["muted", "surface-tint"],
  ["primary", "surface"],
  ["primary", "surface-raised"],
  ["primary", "surface-tint"],
  ["on-primary", "primary"],
  ["on-primary", "primary-hover"],
  ["on-success", "success"],
  ["on-success", "success-text"],
  ["on-danger", "danger"],
  ["on-danger", "danger-hover"],
  ["link", "surface"],
  ["link", "surface-raised"],
  ["link", "surface-subtle"],
  ["link", "surface-tint"],
  ["success-text", "success-bg"],
  ["success-text", "surface"],
  ["success-text", "surface-raised"],
  ["danger-text", "danger-bg"],
  ["danger-text", "surface"],
  ["danger-text", "surface-raised"],
  ["warning-text", "warning-bg"],
  ["warning-text", "surface"],
  ["warning-text", "surface-raised"],
  ["info-text", "info-bg"],
  ["info-text", "surface"],
  ["info-text", "surface-raised"],
  ["neutral-text", "neutral-bg"],
  ["on-scrim", "scrim-solid"],
];

/** Non-text colours (control borders, icons, focus) that must reach 3:1 on their surfaces. */
const UI_PAIRS: ReadonlyArray<[string, string]> = [
  ["control", "surface"],
  ["control", "surface-raised"],
  ["control", "surface-subtle"],
  ["focus", "surface"],
  ["focus", "surface-raised"],
  ["focus", "surface-subtle"],
  ["focus", "surface-tint"],
  ["primary", "surface"],
  ["primary", "surface-raised"],
  ["success", "surface"],
  ["success", "surface-raised"],
  ["danger", "surface"],
  ["danger", "surface-raised"],
  ["warning", "surface"],
  ["warning", "surface-raised"],
  ["info", "surface"],
  ["info", "surface-raised"],
];

function check(
  scheme: string,
  tokens: Record<string, string>,
  pairs: ReadonlyArray<[string, string]>,
  minimum: number,
): void {
  for (const [fg, bg] of pairs) {
    it(`${scheme}: ${fg} on ${bg} is at least ${minimum}:1`, () => {
      const foreground = tokens[fg];
      const background = tokens[bg];
      expect(foreground, `--color-${fg} is defined`).toBeDefined();
      expect(background, `--color-${bg} is defined`).toBeDefined();
      expect(contrastRatio(foreground as string, background as string)).toBeGreaterThanOrEqual(
        minimum,
      );
    });
  }
}

describe("design token contrast", () => {
  // The scrim is translucent; text on it is checked against black, its opaque base.
  const withScrim = (tokens: Record<string, string>): Record<string, string> => ({
    ...tokens,
    "scrim-solid": "#000000",
  });
  for (const [scheme, tokens] of [
    ["light", withScrim(light)],
    ["dark", withScrim(dark)],
  ] as const) {
    describe(scheme, () => {
      check(scheme, tokens, TEXT_PAIRS, TEXT_CONTRAST);
      check(scheme, tokens, UI_PAIRS, UI_CONTRAST);
    });
  }
});

describe("neutral preset", () => {
  const neutral = hexTokens(block(read("themes/neutral.css"), "@media not"));

  it("restates only whitelisted brand colours", () => {
    expect(Object.keys(neutral).sort()).toEqual(
      ["link", "primary", "primary-hover", "surface-tint"].sort(),
    );
  });

  it("matches the base light tokens", () => {
    for (const [name, value] of Object.entries(neutral)) {
      expect(value.toLowerCase(), `--color-${name}`).toBe(light[name]?.toLowerCase());
    }
  });
});

describe("no LMS-named tokens", () => {
  it("never uses --pgn-, --mds- or --ic- names", () => {
    for (const file of ["index.css", "themes/neutral.css"]) {
      expect(read(file)).not.toMatch(/--(pgn|mds|ic)-/);
    }
  });
});
