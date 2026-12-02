import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  brandProperties,
  contrastRatio,
  DARK_SURFACE,
  TEXT_CONTRAST,
  UI_CONTRAST,
} from "../lib/theme";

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
  // Fallback tones for images that are missing: the initials and the category icon on them.
  ["on-tone-sky", "tone-sky"],
  ["on-tone-mint", "tone-mint"],
  ["on-tone-sand", "tone-sand"],
  ["on-tone-rose", "tone-rose"],
  ["on-tone-lilac", "tone-lilac"],
  ["on-tone-teal", "tone-teal"],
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

const PRESETS = ["neutral", "openedx", "moodle", "canvas"] as const;
const WHITELIST_COLOURS = ["link", "primary", "primary-hover", "surface", "surface-tint"];

/** Light-mode colour overrides a preset declares, and the whole file for structure checks. */
function presetLight(name: string): Record<string, string> {
  return hexTokens(block(read(`themes/${name}.css`), "@media not"));
}

describe("presets", () => {
  it("neutral restates exactly the base light brand tokens", () => {
    const neutral = presetLight("neutral");
    expect(Object.keys(neutral).sort()).toEqual(
      ["link", "primary", "primary-hover", "surface-tint"].sort(),
    );
    for (const [name, value] of Object.entries(neutral)) {
      expect(value.toLowerCase(), `--color-${name}`).toBe(light[name]?.toLowerCase());
    }
  });

  for (const name of PRESETS) {
    describe(name, () => {
      const css = read(`themes/${name}.css`);
      const overrides = presetLight(name);
      const tokens: Record<string, string> = {
        ...light,
        ...overrides,
        "scrim-solid": "#000000",
      };

      it("redefines only whitelisted colour tokens, in light mode only", () => {
        for (const key of Object.keys(overrides)) {
          expect(WHITELIST_COLOURS, `--color-${key}`).toContain(key);
        }
        const code = css.replace(/\/\*[\s\S]*?\*\//g, "");
        // The only media query is `not dark`, and every colour sits inside it.
        expect([...code.matchAll(/@media([^{]*)\{/g)].map((m) => m[1]?.trim())).toEqual([
          "not (prefers-color-scheme: dark)",
        ]);
        const outside = code.replace(/@media[^{]*\{[\s\S]*?\n\}\n/, "");
        expect(outside).not.toMatch(/--color-/);
      });

      it("never sets a dark value or a token outside the whitelist", () => {
        const declared = [...css.matchAll(/^\s*(--[a-z-]+):/gm)].map((m) => m[1]);
        const allowed = new Set([
          "--color-primary",
          "--color-primary-hover",
          "--color-link",
          "--color-surface-tint",
          "--color-surface",
          "--font-sans",
          "--radius-control",
          "--radius-card",
        ]);
        for (const token of declared) expect(allowed, token).toContain(token);
      });

      it("keeps the full light contrast matrix", () => {
        const failures: string[] = [];
        for (const [pairs, minimum] of [
          [TEXT_PAIRS, TEXT_CONTRAST],
          [UI_PAIRS, UI_CONTRAST],
        ] as const) {
          for (const [fg, bg] of pairs) {
            const ratio = contrastRatio(tokens[fg] as string, tokens[bg] as string);
            if (ratio < minimum) failures.push(`${fg} on ${bg}: ${ratio.toFixed(2)} < ${minimum}`);
          }
        }
        expect(failures).toEqual([]);
      });

      it("meets 4.5:1 for brand text on white, subtle and tint, and on-primary", () => {
        for (const bg of [
          "#ffffff",
          tokens["surface-subtle"],
          tokens["surface-tint"],
        ] as string[]) {
          // Brand-coloured text is the link colour; `primary` text only sits on the white page.
          expect(contrastRatio(tokens.link as string, bg), `link on ${bg}`).toBeGreaterThanOrEqual(
            TEXT_CONTRAST,
          );
        }
        for (const fill of ["primary", "primary-hover"]) {
          expect(
            contrastRatio(tokens["on-primary"] as string, tokens[fill] as string),
            `on-primary on ${fill}`,
          ).toBeGreaterThanOrEqual(TEXT_CONTRAST);
        }
        expect(contrastRatio(tokens.primary as string, "#ffffff")).toBeGreaterThanOrEqual(
          TEXT_CONTRAST,
        );
        // UI components: the brand colour is a fill and an outline, so 3:1 on every surface.
        for (const bg of [
          "#ffffff",
          tokens["surface-subtle"],
          tokens["surface-tint"],
        ] as string[]) {
          expect(contrastRatio(tokens.primary as string, bg)).toBeGreaterThanOrEqual(UI_CONTRAST);
        }
        expect(contrastRatio(tokens["primary-hover"] as string, "#ffffff")).toBeGreaterThanOrEqual(
          UI_CONTRAST,
        );
      });

      it("is handled by the dark-mode guard without moving a passing light colour", () => {
        const primary = tokens.primary as string;
        const lightResult = brandProperties(primary, false);
        expect(lightResult.properties["--color-primary"]).toBe(primary);
        expect(lightResult.properties["--color-link"]).toBe(primary);
        const dark = brandProperties(primary, true);
        for (const key of ["--color-primary", "--color-link"] as const) {
          expect(
            contrastRatio(dark.properties[key] as string, DARK_SURFACE),
            key,
          ).toBeGreaterThanOrEqual(TEXT_CONTRAST);
        }
      });
    });
  }

  it("canvas primary passes only barely and is never lightened", () => {
    const ratio = contrastRatio("#2b7abc", "#ffffff");
    expect(ratio).toBeGreaterThanOrEqual(TEXT_CONTRAST);
    expect(ratio).toBeLessThan(4.6);
    const result = brandProperties("#2B7ABC", false);
    expect(result.properties["--color-primary"]).toBe("#2B7ABC");
    expect(result.properties["--color-link"]).toBe("#2B7ABC");
    expect(result.warnings).toEqual([]);
  });
});

describe("no LMS-named tokens", () => {
  it("never uses --pgn-, --mds- or --ic- names", () => {
    for (const file of ["index.css", ...PRESETS.map((n) => `themes/${n}.css`)]) {
      expect(read(file)).not.toMatch(/--(pgn|mds|ic)-/);
    }
  });
});
