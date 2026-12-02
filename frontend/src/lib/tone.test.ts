import { describe, expect, it } from "vitest";
import { eventToneKey, hashKey, monogramFor, TONES, toneClassesFor } from "./tone";

const FILL_CLASSES = TONES.map((tone) => `bg-tone-${tone}`);
const INK_CLASSES = TONES.map((tone) => `text-on-tone-${tone}`);

describe("hashKey", () => {
  it("gives the same number for the same text, every time", () => {
    expect(hashKey("Robotics & Autonomous Systems Society")).toBe(
      hashKey("Robotics & Autonomous Systems Society"),
    );
  });

  it("returns an unsigned 32-bit integer", () => {
    for (const key of ["", "a", "Campus Culinary & Fermentation Guild", "🙂 emoji"]) {
      const value = hashKey(key);
      expect(Number.isInteger(value)).toBe(true);
      expect(value).toBeGreaterThanOrEqual(0);
      expect(value).toBeLessThanOrEqual(0xffffffff);
    }
  });

  it("separates keys that differ by one character", () => {
    expect(hashKey("club-1")).not.toBe(hashKey("club-2"));
  });
});

describe("toneClassesFor", () => {
  it("always returns a class pair from the palette", () => {
    for (const key of ["", "Robotics", "3f2c9d6e-4b1a-4c8e-9f7d-1a2b3c4d5e6f", "Chess"]) {
      const { fill, ink } = toneClassesFor(key);
      expect(FILL_CLASSES).toContain(fill);
      expect(INK_CLASSES).toContain(ink);
    }
  });

  it("gives a key the same tone on every call", () => {
    expect(toneClassesFor("Chess Club")).toEqual(toneClassesFor("Chess Club"));
  });

  it("spreads many keys across all six tones, so the palette is actually used", () => {
    const used = new Set<string>();
    for (let index = 0; index < 120; index++) {
      used.add(toneClassesFor(`club ${index}`).fill);
    }
    expect([...used].sort()).toEqual([...FILL_CLASSES].sort());
  });
});

describe("eventToneKey", () => {
  it("keys a one-off event by its own id", () => {
    expect(eventToneKey({ id: "event-1", series: null })).toBe("event-1");
    expect(eventToneKey({ id: "event-2" })).toBe("event-2");
  });

  it("keys every date of a series by the series id", () => {
    const series = { id: "series-7" };
    expect(eventToneKey({ id: "date-1", series })).toBe("series-7");
    expect(eventToneKey({ id: "date-2", series })).toBe("series-7");
  });

  it("gives every date of one series the same tone, and a one-off event its own", () => {
    const series = { id: "3f2c9d6e-4b1a-4c8e-9f7d-1a2b3c4d5e6f" };
    const first = toneClassesFor(eventToneKey({ id: "date-1", series }));
    const second = toneClassesFor(eventToneKey({ id: "date-2", series }));
    expect(second).toEqual(first);
    expect(eventToneKey({ id: "one-off", series: null })).not.toBe(series.id);
  });
});

describe("monogramFor", () => {
  it("takes the first letter of the first two words", () => {
    expect(monogramFor("Robotics & Autonomous Systems Society")).toBe("RA");
    expect(monogramFor("Chess Club")).toBe("CC");
  });

  it("skips words that do not start with a letter or digit", () => {
    expect(monogramFor("& Friends")).toBe("F");
    expect(monogramFor("  maker  space ")).toBe("MS");
  });

  it("uses digits and upper-cases the result", () => {
    expect(monogramFor("3d printing")).toBe("3P");
  });

  it("falls back to a question mark when there is no usable word", () => {
    expect(monogramFor("")).toBe("?");
    expect(monogramFor("  ")).toBe("?");
    expect(monogramFor("!!!")).toBe("?");
  });
});
