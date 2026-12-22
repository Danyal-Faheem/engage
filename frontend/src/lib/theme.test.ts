import { afterEach, describe, expect, it, vi } from "vitest";
import {
  applyTheme,
  brandProperties,
  contrastRatio,
  DARK_SURFACE,
  darkenOklch,
  deriveBrandColours,
  ensureContrast,
  lightenOklch,
  pickOnColour,
  readInlinedTheme,
  TEXT_CONTRAST,
  type ThemeConfig,
} from "./theme";

describe("contrastRatio", () => {
  it("is 21 for black on white and 1 for identical colours", () => {
    expect(contrastRatio("#000000", "#ffffff")).toBeCloseTo(21, 5);
    expect(contrastRatio("#1d5fa6", "#1d5fa6")).toBeCloseTo(1, 5);
  });

  it("matches the ratios recorded in the plan (primary on white 6.48)", () => {
    expect(contrastRatio("#1d5fa6", "#ffffff")).toBeCloseTo(6.48, 1);
  });

  it("rejects malformed colours", () => {
    expect(() => contrastRatio("blue", "#ffffff")).toThrow();
  });
});

describe("OKLCH helpers", () => {
  it("darkens and lightens without leaving the gamut", () => {
    expect(contrastRatio(darkenOklch("#2b7abc", 0.2), "#ffffff")).toBeGreaterThan(
      contrastRatio("#2b7abc", "#ffffff"),
    );
    expect(contrastRatio(lightenOklch("#1d5fa6", 0.4), "#000000")).toBeGreaterThan(
      contrastRatio("#1d5fa6", "#000000"),
    );
  });

  it("returns the colour untouched when it already passes", () => {
    expect(ensureContrast("#0b5cad", "#ffffff", TEXT_CONTRAST, "darken")).toBe("#0b5cad");
  });

  it("darkens a light brand colour until it is readable as link text", () => {
    const link = ensureContrast("#f2c14e", "#ffffff", TEXT_CONTRAST, "darken");
    expect(contrastRatio(link, "#ffffff")).toBeGreaterThanOrEqual(TEXT_CONTRAST);
  });
});

describe("pickOnColour", () => {
  it("uses white on dark brands and near-black on light ones", () => {
    expect(pickOnColour("#15376d").colour).toBe("#FFFFFF");
    expect(pickOnColour("#f2c14e").colour).not.toBe("#FFFFFF");
    expect(pickOnColour("#f2c14e").passes).toBe(true);
  });
});

describe("deriveBrandColours", () => {
  it("does not lighten a passing brand colour for its link", () => {
    const derived = deriveBrandColours("#2b7abc");
    expect(contrastRatio(derived.link, "#ffffff")).toBeGreaterThanOrEqual(TEXT_CONTRAST);
    expect(derived.warnings).toEqual([]);
  });
});

describe("link guard", () => {
  it("leaves #2B7ABC alone: it passes 4.5:1 on white and must not be lightened", () => {
    const { properties, warnings } = brandProperties("#2B7ABC", false);
    expect(properties["--color-primary"]).toBe("#2B7ABC");
    expect(properties["--color-link"]).toBe("#2B7ABC");
    expect(warnings).toEqual([]);
  });

  it("darkens link text for a light brand colour and says so", () => {
    const { properties, warnings } = brandProperties("#F2C14E", false);
    expect(properties["--color-primary"]).toBe("#F2C14E");
    expect(contrastRatio(properties["--color-link"] ?? "", "#ffffff")).toBeGreaterThanOrEqual(
      TEXT_CONTRAST,
    );
    expect(warnings.join(" ")).toMatch(/link text darkened/);
  });

  it("picks an on-primary colour that passes 4.5:1 on the brand fill", () => {
    for (const brand of ["#15376D", "#F2C14E", "#2B7ABC", "#0F6CBF", "#C32D3A"]) {
      const { properties } = brandProperties(brand, false);
      expect(
        contrastRatio(properties["--color-on-primary"] ?? "", brand),
        brand,
      ).toBeGreaterThanOrEqual(TEXT_CONTRAST);
    }
  });

  it("derives hover about 20% darker in OKLCH", () => {
    const { properties } = brandProperties("#1D5FA6", false);
    expect(properties["--color-primary-hover"]).toBe(darkenOklch("#1D5FA6", 0.2));
  });

  it("never sets the active colour (it stays a color-mix in the stylesheet)", () => {
    expect(brandProperties("#1D5FA6", false).properties).not.toHaveProperty(
      "--color-primary-active",
    );
  });
});

describe("dark mode lift", () => {
  it("lifts a dark brand colour to 4.5:1 on the dark surface", () => {
    const { properties, warnings } = brandProperties("#15376D", true);
    expect(contrastRatio(properties["--color-primary"] ?? "", DARK_SURFACE)).toBeGreaterThanOrEqual(
      TEXT_CONTRAST,
    );
    expect(contrastRatio(properties["--color-link"] ?? "", DARK_SURFACE)).toBeGreaterThanOrEqual(
      TEXT_CONTRAST,
    );
    expect(warnings).toEqual([]);
  });

  it("keeps a colour that already passes on the dark surface", () => {
    expect(brandProperties("#8CBCF0", true).properties["--color-primary"]).toBe("#8CBCF0");
  });

  it("picks an on-primary that reads on the lifted fill", () => {
    const { properties } = brandProperties("#15376D", true);
    expect(
      contrastRatio(properties["--color-on-primary"] ?? "", properties["--color-primary"] ?? ""),
    ).toBeGreaterThanOrEqual(TEXT_CONTRAST);
  });
});

function fakeRoot() {
  const attrs = new Map<string, string>();
  const style = new Map<string, string>();
  const root = {
    setAttribute: (k: string, v: string) => attrs.set(k, v),
    style: {
      setProperty: (k: string, v: string) => style.set(k, v),
      removeProperty: (k: string) => style.delete(k),
    },
  } as unknown as HTMLElement;
  return { root, attrs, style };
}

function fakeWindow(dark: boolean) {
  const listeners: Array<() => void> = [];
  const query = {
    matches: dark,
    addEventListener: (_: string, fn: () => void) => listeners.push(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.splice(listeners.indexOf(fn), 1),
  };
  const win = { matchMedia: () => query } as unknown as Window;
  return { win, query, listeners };
}

const theme: ThemeConfig = {
  preset: "moodle",
  primary: "#F2C14E",
  logoUrl: null,
  name: "Uni",
  campus_timezone: null,
};

describe("applyTheme", () => {
  afterEach(() => vi.restoreAllMocks());

  it("writes data-theme and inline brand properties, and warns about a darkened link", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { root, attrs, style } = fakeRoot();
    applyTheme(theme, root, fakeWindow(false).win);

    expect(attrs.get("data-theme")).toBe("moodle");
    expect(style.get("--color-primary")).toBe("#F2C14E");
    expect(style.has("--color-link")).toBe(true);
    expect(warn).toHaveBeenCalledOnce();
  });

  it("does not override colours without a valid institution colour", () => {
    const { root, attrs, style } = fakeRoot();
    applyTheme({ ...theme, primary: "not-a-colour" }, root, fakeWindow(false).win);

    expect(attrs.get("data-theme")).toBe("moodle");
    expect(style.size).toBe(0);
  });

  it("re-derives when the OS scheme changes, and cleans up", () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const { root, style } = fakeRoot();
    const { win, query, listeners } = fakeWindow(false);
    const dispose = applyTheme({ ...theme, primary: "#15376D" }, root, win);
    expect(style.get("--color-primary")).toBe("#15376D");

    query.matches = true;
    for (const fn of [...listeners]) {
      fn();
    }
    expect(style.get("--color-primary")).not.toBe("#15376D");

    dispose();
    expect(style.size).toBe(0);
    expect(listeners).toHaveLength(0);
  });
});

describe("readInlinedTheme", () => {
  const docWith = (text: string | null) =>
    ({
      getElementById: () => (text === null ? null : { textContent: text }),
    }) as unknown as Document;

  it("parses the server JSON", () => {
    expect(
      readInlinedTheme(
        docWith(
          '{"preset":"canvas","primary":"#2B7ABC","logoUrl":"/l.svg","name":"Hub","campus_timezone":"Asia/Dubai"}',
        ),
      ),
    ).toEqual({
      preset: "canvas",
      primary: "#2B7ABC",
      logoUrl: "/l.svg",
      name: "Hub",
      campus_timezone: "Asia/Dubai",
    });
  });

  it("returns null when absent or malformed", () => {
    expect(readInlinedTheme(docWith(null))).toBeNull();
    expect(readInlinedTheme(docWith("{oops"))).toBeNull();
  });

  it("defaults missing fields", () => {
    expect(readInlinedTheme(docWith('{"primary":null}'))).toEqual({
      preset: "neutral",
      primary: null,
      logoUrl: null,
      name: "Engage",
      campus_timezone: null,
    });
  });
});
