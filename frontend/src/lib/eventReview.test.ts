import { describe, expect, it } from "vitest";
import type { CampusEvent, OrganizationShort } from "../types";
import {
  coHostCandidates,
  draftPublishAction,
  hostedByLine,
  joinNames,
  reviewNotice,
} from "./eventReview";

function club(id: string, name: string, kind: "club" | "course_space" = "club"): OrganizationShort {
  return { id, slug: id, name, category: "academic", logo_url: "", kind };
}

describe("reviewNotice", () => {
  it("tells officers a waiting event is submitted and what happens next", () => {
    const notice = reviewNotice({ status: "pending_review", latest_review: null });
    expect(notice?.variant).toBe("info");
    expect(notice?.title).toBe("Submitted for review");
    expect(notice?.body).toContain("Staff will publish it");
  });

  it("shows the reviewer's comment on a draft that was sent back", () => {
    const notice = reviewNotice({
      status: "draft",
      latest_review: {
        decision: "changes_requested",
        comment: "Add the room number.",
        created_at: "2026-12-01T10:00:00Z",
      },
    });
    expect(notice).toEqual({
      variant: "warning",
      title: "Changes requested",
      body: "Add the room number.",
    });
  });

  it("says nothing for a live event or an approved draft", () => {
    expect(reviewNotice({ status: "published", latest_review: null })).toBeNull();
    expect(
      reviewNotice({
        status: "draft",
        latest_review: { decision: "approved", comment: "", created_at: "2026-12-01T10:00:00Z" },
      }),
    ).toBeNull();
  });

  it("does not read a decision into events that have none", () => {
    const event: Pick<CampusEvent, "status" | "latest_review"> = {
      status: "draft",
      latest_review: null,
    };
    expect(reviewNotice(event)).toBeNull();
  });
});

describe("draftPublishAction", () => {
  const series = { id: "s1", summary: "Every Tuesday", published: false };
  const sentBack = {
    decision: "changes_requested" as const,
    comment: "Fix the room.",
    created_at: "2026-12-01T10:00:00Z",
  };

  it("publishes all dates for a draft series that has not been sent back", () => {
    expect(draftPublishAction({ status: "draft", series, latest_review: null })).toBe("all-dates");
  });

  it("publishes just this date for a withdrawn date of a series that is already live", () => {
    const liveSeries = { id: "s1", summary: "Every Tuesday", published: true };
    expect(draftPublishAction({ status: "draft", series: liveSeries, latest_review: null })).toBe(
      "this-date",
    );
  });

  it("publishes just this date once a series date was sent back for changes", () => {
    expect(draftPublishAction({ status: "draft", series, latest_review: sentBack })).toBe(
      "this-date",
    );
  });

  it("publishes a one-off draft as this date", () => {
    expect(draftPublishAction({ status: "draft", series: null, latest_review: null })).toBe(
      "this-date",
    );
  });

  it("offers no publish action once the event is not a draft", () => {
    expect(
      draftPublishAction({ status: "pending_review", series, latest_review: null }),
    ).toBeNull();
    expect(
      draftPublishAction({ status: "published", series: null, latest_review: null }),
    ).toBeNull();
  });
});

describe("joinNames", () => {
  it("joins one, two and three or more names in plain English", () => {
    expect(joinNames([])).toBe("");
    expect(joinNames(["Robotics"])).toBe("Robotics");
    expect(joinNames(["Robotics", "Chess"])).toBe("Robotics and Chess");
    expect(joinNames(["Robotics", "Chess", "Debate"])).toBe("Robotics, Chess and Debate");
  });
});

describe("hostedByLine", () => {
  it("names only the host when nothing co-hosts", () => {
    expect(hostedByLine(club("a", "Robotics"), [])).toBe("Hosted by Robotics");
  });

  it("adds the co-hosts after the host", () => {
    expect(hostedByLine(club("a", "Robotics"), [club("b", "Chess")])).toBe(
      "Hosted by Robotics with Chess",
    );
  });
});

describe("coHostCandidates", () => {
  it("offers active clubs that are neither the host nor already co-hosting", () => {
    const clubs = [club("host", "Host"), club("c1", "One"), club("c2", "Two"), club("c3", "Three")];
    const offered = coHostCandidates(clubs, "host", ["c2"]);
    expect(offered.map((c) => c.id)).toEqual(["c1", "c3"]);
  });

  it("leaves out course spaces, which are not clubs", () => {
    const clubs = [club("space", "Course space", "course_space"), club("c1", "One")];
    expect(coHostCandidates(clubs, "host", []).map((c) => c.id)).toEqual(["c1"]);
  });
});
