/**
 * Colour maths for the theme layer: WCAG contrast, OKLCH darkening and on-colour selection.
 *
 * Pure functions with no DOM or network access, so the same code runs in the browser (institution
 * colour guard) and in the token contrast unit test.
 */

/** A colour as three sRGB channels in the 0-255 range. */
export type Rgb = readonly [number, number, number];

/** Minimum contrast ratio for text (WCAG 2.2 SC 1.4.3). */
export const TEXT_CONTRAST = 4.5;
/** Minimum contrast ratio for UI components and graphics (WCAG 2.2 SC 1.4.11). */
export const UI_CONTRAST = 3;

const HEX_PATTERN = /^#([0-9a-fA-F]{6})$/;

/**
 * Parses a `#RRGGBB` colour.
 *
 * @param hex - Six digit hexadecimal colour with a leading `#`.
 * @returns The sRGB channels.
 * @throws Error when the value is not a six digit hex colour.
 */
export function parseHex(hex: string): Rgb {
  const match = HEX_PATTERN.exec(hex.trim());
  if (!match?.[1]) {
    throw new Error(`Expected a #RRGGBB colour, got "${hex}"`);
  }
  const value = Number.parseInt(match[1], 16);
  return [(value >> 16) & 255, (value >> 8) & 255, value & 255];
}

/**
 * Formats sRGB channels as a lowercase `#rrggbb` colour, clamping and rounding each channel.
 *
 * @param rgb - sRGB channels in the 0-255 range.
 * @returns The hex colour.
 */
export function toHex(rgb: Rgb): string {
  const channel = (n: number): string =>
    Math.round(Math.min(255, Math.max(0, n)))
      .toString(16)
      .padStart(2, "0");
  return `#${channel(rgb[0])}${channel(rgb[1])}${channel(rgb[2])}`;
}

function linearise(channel: number): number {
  const c = channel / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

/**
 * Computes WCAG relative luminance.
 *
 * @param hex - Colour as `#RRGGBB`.
 * @returns Luminance between 0 (black) and 1 (white).
 */
export function relativeLuminance(hex: string): number {
  const [r, g, b] = parseHex(hex);
  return 0.2126 * linearise(r) + 0.7152 * linearise(g) + 0.0722 * linearise(b);
}

/**
 * Computes the WCAG contrast ratio between two colours.
 *
 * @param a - First colour as `#RRGGBB`.
 * @param b - Second colour as `#RRGGBB`.
 * @returns Ratio from 1 to 21; symmetric in its arguments.
 */
export function contrastRatio(a: string, b: string): number {
  const la = relativeLuminance(a);
  const lb = relativeLuminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

/** A colour in OKLCH: lightness 0-1, chroma and hue in degrees. */
interface Oklch {
  l: number;
  c: number;
  h: number;
}

function hexToOklch(hex: string): Oklch {
  const [r, g, b] = parseHex(hex).map(linearise) as [number, number, number];
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  const lightness = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s;
  const a = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s;
  const bb = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;
  return {
    l: lightness,
    c: Math.hypot(a, bb),
    h: ((Math.atan2(bb, a) * 180) / Math.PI + 360) % 360,
  };
}

function delinearise(channel: number): number {
  const c = Math.min(1, Math.max(0, channel));
  return 255 * (c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055);
}

function oklchToHex({ l, c, h }: Oklch): string {
  const a = c * Math.cos((h * Math.PI) / 180);
  const b = c * Math.sin((h * Math.PI) / 180);
  const l_ = (l + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m_ = (l - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s_ = (l - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return toHex([
    delinearise(4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_),
    delinearise(-1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_),
    delinearise(-0.0041960863 * l_ - 0.7034186147 * m_ + 1.707614701 * s_),
  ]);
}

/**
 * Darkens a colour by scaling its OKLCH lightness, keeping chroma and hue.
 *
 * @param hex - Colour as `#RRGGBB`.
 * @param amount - Fraction of lightness to remove, 0 to 1 (0.2 is about 20% darker).
 * @returns The darker colour as `#rrggbb`.
 */
export function darkenOklch(hex: string, amount: number): string {
  const { l, c, h } = hexToOklch(hex);
  return oklchToHex({ l: l * (1 - amount), c, h });
}

/**
 * Lightens a colour by moving its OKLCH lightness towards white by a fraction of the remaining
 * distance, keeping chroma and hue.
 *
 * @param hex - Colour as `#RRGGBB`.
 * @param amount - Fraction of the remaining lightness to add, 0 to 1.
 * @returns The lighter colour as `#rrggbb`.
 */
export function lightenOklch(hex: string, amount: number): string {
  const { l, c, h } = hexToOklch(hex);
  return oklchToHex({ l: l + (1 - l) * amount, c, h });
}

/** Near-black used as the foreground on light brand colours. */
export const DARK_ON_COLOUR = "#0A1E38";
/** White used as the foreground on dark brand colours. */
export const LIGHT_ON_COLOUR = "#FFFFFF";

/**
 * Picks the foreground (white or near-black) with the higher contrast on a background.
 *
 * @param background - Fill colour as `#RRGGBB`.
 * @returns The on-colour, and whether it reaches the 4.5:1 text ratio.
 */
export function pickOnColour(background: string): { colour: string; passes: boolean } {
  const light = contrastRatio(background, LIGHT_ON_COLOUR);
  const dark = contrastRatio(background, DARK_ON_COLOUR);
  const colour = light >= dark ? LIGHT_ON_COLOUR : DARK_ON_COLOUR;
  return { colour, passes: Math.max(light, dark) >= TEXT_CONTRAST };
}

/**
 * Moves a colour along the OKLCH lightness axis until it reaches a contrast ratio on a
 * background, using the smallest step that works.
 *
 * @param colour - Colour to adjust as `#RRGGBB`.
 * @param background - Colour it is drawn on, as `#RRGGBB`.
 * @param minimum - Required contrast ratio.
 * @param direction - `darken` for light surfaces, `lighten` for dark ones.
 * @returns The adjusted colour, or the input when it already passes.
 */
export function ensureContrast(
  colour: string,
  background: string,
  minimum: number,
  direction: "darken" | "lighten",
): string {
  let candidate = colour;
  for (let step = 1; step <= 100 && contrastRatio(candidate, background) < minimum; step++) {
    candidate =
      direction === "darken" ? darkenOklch(colour, step / 100) : lightenOklch(colour, step / 100);
  }
  return candidate;
}

/**
 * Derives the interaction colours for an institution brand colour.
 *
 * The hover colour is about 20% darker in OKLCH. The link colour is darkened (never lightened)
 * until it reaches 4.5:1 on the surface. The on-primary colour is whichever of white and
 * near-black reads better on the brand colour.
 *
 * @param primary - Brand colour as `#RRGGBB`.
 * @param surface - Page surface colour as `#RRGGBB`.
 * @returns Derived colours plus warnings for any ratio that could not be met.
 */
export function deriveBrandColours(
  primary: string,
  surface = "#FFFFFF",
): { hover: string; link: string; onPrimary: string; warnings: string[] } {
  const warnings: string[] = [];
  const link = ensureContrast(primary, surface, TEXT_CONTRAST, "darken");
  if (contrastRatio(link, surface) < TEXT_CONTRAST) {
    warnings.push(`Link colour cannot reach ${TEXT_CONTRAST}:1 on ${surface}`);
  } else if (link !== primary) {
    warnings.push(
      `Brand colour ${primary} is below ${TEXT_CONTRAST}:1 on ${surface}; link text darkened to ${link}`,
    );
  }
  const onPrimary = pickOnColour(primary);
  if (!onPrimary.passes) {
    warnings.push(`No foreground reaches ${TEXT_CONTRAST}:1 on ${primary}`);
  }
  return { hover: darkenOklch(primary, 0.2), link, onPrimary: onPrimary.colour, warnings };
}

/** Lightest dark-mode surface (`--color-surface-subtle`); text that passes here passes on all. */
export const DARK_SURFACE = "#262C33";

/** Institution theme as served by `GET /api/v1/theme/` and inlined in the page. */
export interface ThemeConfig {
  /** Preset id written to `data-theme`. */
  preset: string;
  /** Institution colour as `#RRGGBB`, or null to keep the preset's colour. */
  primary: string | null;
  /** Logo URL (https or same-origin path), or null for the name wordmark. */
  logoUrl: string | null;
  /** Brand name: header text and logo alt. */
  name: string;
  /** The campus IANA time zone, or null when the campus has not set one. */
  campus_timezone: string | null;
}

/** Name shown when no theme is available. */
export const DEFAULT_BRAND_NAME = "Engage";

/**
 * Computes the custom properties an institution colour overrides on `<html>`.
 *
 * Light mode keeps the colour as given and derives hover, link, tint and on-primary. Dark mode
 * lifts primary and link (never darker than given) to 4.5:1 on the dark surface. A colour that
 * already passes is never moved, so `#2B7ABC` stays as it is on white.
 * `--color-primary-active` is not set: it stays the `color-mix` from the stylesheet.
 *
 * @param primary - Institution colour as `#RRGGBB`.
 * @param dark - Whether the dark colour scheme is active.
 * @returns Custom property names mapped to values, plus warnings to log.
 */
export function brandProperties(
  primary: string,
  dark: boolean,
): { properties: Record<string, string>; warnings: string[] } {
  if (!dark) {
    const derived = deriveBrandColours(primary);
    return {
      properties: {
        "--color-primary": primary,
        "--color-primary-hover": derived.hover,
        "--color-link": derived.link,
        "--color-surface-tint": lightenOklch(primary, 0.92),
        "--color-on-primary": derived.onPrimary,
      },
      warnings: derived.warnings,
    };
  }
  const lifted = ensureContrast(primary, DARK_SURFACE, TEXT_CONTRAST, "lighten");
  const warnings: string[] = [];
  if (contrastRatio(lifted, DARK_SURFACE) < TEXT_CONTRAST) {
    warnings.push(`Brand colour ${primary} cannot reach ${TEXT_CONTRAST}:1 on the dark surface`);
  }
  return {
    properties: {
      "--color-primary": lifted,
      "--color-primary-hover": lightenOklch(lifted, 0.2),
      "--color-link": lifted,
      "--color-surface-tint": darkenOklch(primary, 0.75),
      "--color-on-primary": pickOnColour(lifted).colour,
    },
    warnings,
  };
}

/**
 * Reads the theme the server inlined into the page, if any.
 *
 * @param doc - Document to read; defaults to the global one.
 * @returns The parsed theme, or null when absent or malformed (for example under `vite dev`).
 */
export function readInlinedTheme(doc: Document = document): ThemeConfig | null {
  try {
    const text = doc.getElementById("engage-theme")?.textContent;
    const raw: unknown = text ? JSON.parse(text) : null;
    if (typeof raw !== "object" || raw === null) {
      return null;
    }
    const value = raw as Partial<ThemeConfig>;
    return {
      preset: typeof value.preset === "string" ? value.preset : "neutral",
      primary: typeof value.primary === "string" ? value.primary : null,
      logoUrl: typeof value.logoUrl === "string" ? value.logoUrl : null,
      name: typeof value.name === "string" && value.name ? value.name : DEFAULT_BRAND_NAME,
      campus_timezone: typeof value.campus_timezone === "string" ? value.campus_timezone : null,
    };
  } catch {
    return null;
  }
}

const BRAND_PROPERTIES = [
  "--color-primary",
  "--color-primary-hover",
  "--color-link",
  "--color-surface-tint",
  "--color-on-primary",
] as const;

/**
 * Applies the institution override to `<html>` and keeps it in step with the OS colour scheme.
 *
 * Sets `data-theme`, and when a valid institution colour is given writes the brand custom
 * properties inline (highest precedence, above the preset). Warnings go to `console.warn`.
 *
 * @param theme - Theme to apply.
 * @param root - Element receiving the attribute and properties.
 * @param win - Window used for `matchMedia`.
 * @returns A function that stops following the colour scheme and removes the override.
 */
export function applyTheme(
  theme: ThemeConfig,
  root: HTMLElement = document.documentElement,
  win: Window = window,
): () => void {
  root.setAttribute("data-theme", theme.preset);
  const clear = (): void => {
    for (const name of BRAND_PROPERTIES) {
      root.style.removeProperty(name);
    }
  };
  if (!theme.primary || !HEX_PATTERN.test(theme.primary)) {
    clear();
    return clear;
  }
  const primary = theme.primary;
  const query = win.matchMedia("(prefers-color-scheme: dark)");
  const render = (): void => {
    const { properties, warnings } = brandProperties(primary, query.matches);
    for (const [name, value] of Object.entries(properties)) {
      root.style.setProperty(name, value);
    }
    for (const warning of warnings) {
      console.warn(`[engage theme] ${warning}`);
    }
  };
  render();
  query.addEventListener("change", render);
  return () => {
    query.removeEventListener("change", render);
    clear();
  };
}
