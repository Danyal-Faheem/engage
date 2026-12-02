import { CalendarDays, Mic, PartyPopper, Trophy, Users, Wrench } from "lucide-react";
import { describe, expect, it } from "vitest";
import { eventCategoryIcon } from "./categoryIcon";

describe("eventCategoryIcon", () => {
  it("gives each category its own icon", () => {
    expect(eventCategoryIcon("workshop")).toBe(Wrench);
    expect(eventCategoryIcon("social")).toBe(PartyPopper);
    expect(eventCategoryIcon("speaker")).toBe(Mic);
    expect(eventCategoryIcon("competition")).toBe(Trophy);
    expect(eventCategoryIcon("meeting")).toBe(Users);
  });

  it("falls back to a calendar for a category it does not know", () => {
    expect(eventCategoryIcon("")).toBe(CalendarDays);
    expect(eventCategoryIcon("toString")).toBe(CalendarDays);
    expect(eventCategoryIcon("unknown")).toBe(CalendarDays);
  });
});
