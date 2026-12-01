import { describe, expect, it } from "vitest";
import {
  reasonSummary,
  reportReasonLabel,
  resolveActionsFor,
  resolveConsequence,
  resolveNeedsNote,
  targetNoun,
  targetStateLabel,
} from "./contentReports";

describe("reportReasonLabel", () => {
  it("returns the sheet label for a known reason and a plain fallback otherwise", () => {
    expect(reportReasonLabel("harassment")).toBe("Harassment or bullying");
    expect(reportReasonLabel("unknown")).toBe("Something else");
  });
});

describe("targetNoun", () => {
  it("names each kind of reported item in plain words", () => {
    expect(targetNoun("announcement")).toBe("update");
    expect(targetNoun("event")).toBe("event");
    expect(targetNoun("organization")).toBe("club");
  });
});

describe("resolveActionsFor", () => {
  it("offers remove for updates and events, and never remove for clubs", () => {
    expect(resolveActionsFor("announcement").map((action) => action.value)).toEqual([
      "dismiss",
      "remove_content",
    ]);
    expect(resolveActionsFor("event").map((action) => action.value)).toEqual([
      "dismiss",
      "remove_content",
    ]);
    expect(resolveActionsFor("organization").map((action) => action.value)).toEqual([
      "dismiss",
      "actioned",
    ]);
  });

  it("requires a note only when a club is marked actioned", () => {
    expect(resolveNeedsNote("actioned")).toBe(true);
    expect(resolveNeedsNote("dismiss")).toBe(false);
    expect(resolveNeedsNote("remove_content")).toBe(false);
  });
});

describe("reasonSummary", () => {
  it("lists counts in the sheet's reason order and skips empty reasons", () => {
    expect(reasonSummary({ harassment: 1, spam: 2 })).toBe("2 spam, 1 harassment");
    expect(reasonSummary({ spam: 0 })).toBe("");
    expect(reasonSummary({})).toBe("");
  });
});

describe("targetStateLabel", () => {
  it("returns visible text for every state, and Live for anything unexpected", () => {
    expect(targetStateLabel("hidden")).toBe("Hidden while staff review");
    expect(targetStateLabel("removed")).toBe("Removed");
    expect(targetStateLabel("cancelled")).toBe("Cancelled");
    expect(targetStateLabel("archived")).toBe("Archived");
    expect(targetStateLabel("unavailable")).toBe("No longer available");
    expect(targetStateLabel("live")).toBe("Live");
  });
});

describe("resolveConsequence", () => {
  it("says what a removal does to members and the reporters", () => {
    expect(resolveConsequence("announcement", "remove_content")).toContain("leaves their inboxes");
    expect(resolveConsequence("event", "remove_content")).toContain("cancelled");
  });

  it("says a club is left as it is when marked actioned", () => {
    expect(resolveConsequence("organization", "actioned")).toContain("The club stays as it is");
  });
});
