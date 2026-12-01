import { describe, expect, it } from "vitest";
import type { ClubRenewalStatus } from "../types";
import {
  applicationStatusLabel,
  formatLongDate,
  founderStatusText,
  renewalBanner,
  renewalHeading,
  reviewNeedsComment,
  sendReadiness,
} from "./clubRegistration";

const term = {
  id: "t1",
  name: "Spring 2027",
  starts_on: "2027-01-11",
  ends_on: "2027-05-14",
  is_current: true,
};

function renewalStatus(overrides: Partial<ClubRenewalStatus> = {}): ClubRenewalStatus {
  return {
    club_status: "active",
    term,
    window_open: true,
    grace_ends_on: "2027-02-10",
    can_submit: true,
    renewal: null,
    ...overrides,
  };
}

describe("applicationStatusLabel", () => {
  it("gives every status a sentence-case name", () => {
    expect(applicationStatusLabel("draft")).toBe("Draft");
    expect(applicationStatusLabel("submitted")).toBe("Sent for review");
    expect(applicationStatusLabel("changes_requested")).toBe("Changes requested");
    expect(applicationStatusLabel("approved")).toBe("Approved");
    expect(applicationStatusLabel("declined")).toBe("Not approved");
  });
});

describe("sendReadiness", () => {
  it("is ready only with a purpose and enough confirmed founders", () => {
    expect(
      sendReadiness({ confirmed_founder_count: 3, minimum_founders: 3 }, "Weekly games.").ready,
    ).toBe(true);
  });

  it("asks for a purpose and names every missing founder", () => {
    const result = sendReadiness({ confirmed_founder_count: 1, minimum_founders: 3 }, "  ");
    expect(result.ready).toBe(false);
    expect(result.reasons[0]).toBe("Describe what the club does.");
    expect(result.reasons[1]).toContain("Waiting for 2 more founders to confirm.");
  });

  it("uses the singular for one missing founder", () => {
    const result = sendReadiness({ confirmed_founder_count: 2, minimum_founders: 3 }, "Yes");
    expect(result.reasons).toHaveLength(1);
    expect(result.reasons[0]).toContain("Waiting for 1 more founder to confirm.");
  });

  it("never counts a negative number of missing founders", () => {
    expect(sendReadiness({ confirmed_founder_count: 5, minimum_founders: 3 }, "Yes").ready).toBe(
      true,
    );
  });
});

describe("founderStatusText", () => {
  it("says in words whether a founder has confirmed", () => {
    expect(founderStatusText({ confirmed_at: null })).toBe("Waiting to confirm");
    expect(founderStatusText({ confirmed_at: "2027-01-12T09:00:00Z" })).toBe("Confirmed");
  });
});

describe("formatLongDate", () => {
  it("writes a campus day in full and tolerates a missing day", () => {
    expect(formatLongDate("2027-02-10")).toBe("February 10, 2027");
    expect(formatLongDate(null)).toBeNull();
    expect(formatLongDate("not a day")).toBeNull();
  });
});

describe("reviewNeedsComment", () => {
  it("requires a comment for changes and declines only", () => {
    expect(reviewNeedsComment("approve")).toBe(false);
    expect(reviewNeedsComment("request_changes")).toBe(true);
    expect(reviewNeedsComment("decline")).toBe(true);
  });
});

describe("renewalHeading", () => {
  it("names the term in the banner heading", () => {
    expect(renewalHeading("Spring 2027")).toBe("Renew for Spring 2027");
  });
});

describe("renewalBanner", () => {
  it("asks an officer to renew while the window is open and nothing is filed", () => {
    expect(renewalBanner(renewalStatus())).toEqual({
      kind: "ask",
      termName: "Spring 2027",
      deadline: "February 10, 2027",
      lapsed: false,
    });
  });

  it("asks an inactive club to renew late and says so", () => {
    expect(renewalBanner(renewalStatus({ club_status: "inactive" }))).toMatchObject({
      kind: "ask",
      lapsed: true,
    });
  });

  it("shows staff that the window is open but officers have not sent a renewal", () => {
    expect(renewalBanner(renewalStatus({ can_submit: false }))).toEqual({
      kind: "open_waiting",
      termName: "Spring 2027",
    });
  });

  it("reports a filed renewal and an approved one", () => {
    const renewal = {
      id: "r1",
      status: "submitted" as const,
      organization: { slug: "chess", name: "Chess", status: "active" as const },
      term,
      comment: "",
      submitted_at: "2027-01-20T10:00:00Z",
      reviewed_at: null,
    };
    expect(renewalBanner(renewalStatus({ can_submit: false, renewal }))).toEqual({
      kind: "submitted",
      termName: "Spring 2027",
    });
    expect(
      renewalBanner(
        renewalStatus({ can_submit: false, renewal: { ...renewal, status: "approved" } }),
      ),
    ).toEqual({ kind: "approved", termName: "Spring 2027" });
  });

  it("shows a declined renewal with its reason and whether the officer may send it again", () => {
    const declined = renewalStatus({
      renewal: {
        id: "r1",
        status: "declined",
        organization: { slug: "chess", name: "Chess", status: "active" },
        term,
        comment: "Confirm the officer list.",
        submitted_at: "2027-01-20T10:00:00Z",
        reviewed_at: "2027-01-21T10:00:00Z",
      },
    });
    expect(renewalBanner(declined)).toEqual({
      kind: "declined",
      termName: "Spring 2027",
      comment: "Confirm the officer list.",
      canSubmit: true,
    });
  });

  it("says nothing outside a renewal window for an active club", () => {
    expect(renewalBanner(renewalStatus({ window_open: false, term: null }))).toEqual({
      kind: "none",
    });
  });

  it("says a club is inactive when no renewal can be sent now", () => {
    expect(
      renewalBanner(renewalStatus({ club_status: "inactive", window_open: false, term: null })),
    ).toEqual({ kind: "inactive" });
  });
});
