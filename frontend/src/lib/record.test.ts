import { describe, expect, it } from "vitest";
import type { InvolvementTerm } from "../types";
import {
  badgeIssuedLabel,
  clubRoleLabel,
  clubSpanLabel,
  formatRecordDay,
  formatTermRange,
  officerRoleLabel,
  officerRoleSpanLabel,
  parseRecordDay,
  SHARE_EXPIRY_CHOICES,
  sharedByLabel,
  shareExpiryLabel,
  shareUrlFor,
  termSummaryLabel,
} from "./record";

const FALL: Pick<InvolvementTerm, "starts_on" | "ends_on"> = {
  starts_on: "2026-08-24",
  ends_on: "2026-12-18",
};

describe("parseRecordDay", () => {
  it("reads a calendar day as the same local day, whatever the time zone", () => {
    // A UTC parse of "2026-11-03" would report the 2nd in zones west of UTC.
    const day = parseRecordDay("2026-11-03");

    expect(day.getFullYear()).toBe(2026);
    expect(day.getMonth()).toBe(10);
    expect(day.getDate()).toBe(3);
  });
});

describe("formatRecordDay", () => {
  it("formats a day in the short form, such as 3 Nov 2026", () => {
    expect(formatRecordDay("2026-11-03", "en-GB")).toBe("3 Nov 2026");
  });
});

describe("formatTermRange", () => {
  it("joins a term's first and last day", () => {
    expect(formatTermRange(FALL, "en-GB")).toBe("24 Aug 2026 to 18 Dec 2026");
  });

  it("returns null for the Other group, which has no dates", () => {
    expect(formatTermRange({ starts_on: null, ends_on: null }, "en-GB")).toBeNull();
  });
});

describe("clubRoleLabel", () => {
  it("reads a member as Member", () => {
    expect(clubRoleLabel({ role: "member", position_title: "" })).toBe("Member");
  });

  it("shows the officer's seat title", () => {
    expect(clubRoleLabel({ role: "officer", position_title: "Treasurer" })).toBe(
      "Officer · Treasurer",
    );
  });

  it("reads an officer with no seat title as plain Officer", () => {
    expect(clubRoleLabel({ role: "officer", position_title: "" })).toBe("Officer");
    expect(clubRoleLabel({ role: "officer", position_title: "   " })).toBe("Officer");
  });
});

describe("clubSpanLabel", () => {
  it("shows the join date for an active club", () => {
    // ICU spells September "Sept" in some English locales, so both spellings are accepted.
    expect(clubSpanLabel({ status: "active", joined_on: "2026-09-10" }, "en-GB")).toMatch(
      /^Joined 10 Sept? 2026$/,
    );
  });

  it("marks a club the student has left", () => {
    expect(clubSpanLabel({ status: "left", joined_on: "2026-09-10" }, "en-GB")).toMatch(
      /^Joined 10 Sept? 2026 · Left$/,
    );
  });
});

describe("termSummaryLabel", () => {
  const club = {
    organization_name: "Robotics",
    organization_slug: "robotics",
    role: "member",
    position_title: "",
    status: "active",
    joined_on: "2026-09-10",
  };
  const event = {
    title: "Build night",
    club_name: "Robotics",
    club_slug: "robotics",
    starts_on: "2026-10-05",
  };
  const role = {
    organization_name: "Robotics",
    organization_slug: "robotics",
    position_title: "Treasurer",
    started_on: "2026-09-01",
    ended_on: "2026-12-18",
  };

  it("counts clubs and events with plural forms", () => {
    expect(termSummaryLabel({ clubs: [club], events: [event], officer_roles: [] })).toBe(
      "1 club · 1 event",
    );
    expect(termSummaryLabel({ clubs: [club, club], events: [], officer_roles: [] })).toBe(
      "2 clubs",
    );
  });

  it("leaves out the parts that are zero", () => {
    expect(termSummaryLabel({ clubs: [], events: [event], officer_roles: [] })).toBe("1 event");
  });

  it("names a term that holds only a past officer role", () => {
    expect(termSummaryLabel({ clubs: [], events: [], officer_roles: [role] })).toBe(
      "1 past officer role",
    );
    expect(termSummaryLabel({ clubs: [club], events: [], officer_roles: [role, role] })).toBe(
      "1 club · 2 past officer roles",
    );
  });
});

describe("sharing labels", () => {
  it("says who shared the record and when the link stops working", () => {
    expect(sharedByLabel("Ada Lovelace", "2027-01-02", "en-GB")).toBe(
      "Shared by Ada Lovelace · expires 2 Jan 2027",
    );
  });

  it("gives a share link's expiry as a short label", () => {
    expect(shareExpiryLabel("2027-01-02", "en-GB")).toBe("Expires 2 Jan 2027");
  });

  it("builds the share URL on the page's origin", () => {
    expect(shareUrlFor("/record/abc_DEF-123", "https://engage.example.edu")).toBe(
      "https://engage.example.edu/record/abc_DEF-123",
    );
  });

  it("offers 30 days, 90 days and a year", () => {
    expect(SHARE_EXPIRY_CHOICES.map((choice) => choice.days)).toEqual([30, 90, 365]);
  });
});

describe("past officer roles", () => {
  it("shows the seat title, or plain Officer when the seat had none", () => {
    expect(officerRoleLabel({ position_title: "Treasurer" })).toBe("Officer · Treasurer");
    expect(officerRoleLabel({ position_title: "  " })).toBe("Officer");
  });

  it("gives the span the seat was held", () => {
    // ICU spells September "Sept" in some English locales, so both spellings are accepted.
    expect(
      officerRoleSpanLabel({ started_on: "2026-09-01", ended_on: "2026-12-18" }, "en-GB"),
    ).toMatch(/^Served 1 Sept? 2026 to 18 Dec 2026$/);
  });
});

describe("badgeIssuedLabel", () => {
  it("names the issuer and the day the badge was awarded", () => {
    const label = badgeIssuedLabel({ issuer_name: "Robotics", awarded_on: "2026-03-01" }, "en-GB");

    expect(label).toBe("Issued by Robotics · 1 Mar 2026");
  });

  it("keeps the campus name for a campus-wide badge", () => {
    const label = badgeIssuedLabel(
      { issuer_name: "Campus Engage", awarded_on: "2027-03-02" },
      "en-GB",
    );

    expect(label).toBe("Issued by Campus Engage · 2 Mar 2027");
  });
});
