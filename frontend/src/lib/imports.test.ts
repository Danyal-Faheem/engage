import { describe, expect, it } from "vitest";
import {
  applyConsequences,
  cancelledHalfway,
  columnOf,
  countsText,
  hasRowsToApply,
  importStage,
  missingFields,
  repeatedColumns,
  rowTitle,
  rowValueText,
  writtenText,
} from "./imports";

const CHECKED = "2026-10-05T10:30:00Z";

describe("importStage", () => {
  it.each([
    ["reading", [], null, "reading"],
    ["uploaded", ["name"], null, "mapping"],
    ["validating", ["name"], null, "checking"],
    ["validated", ["name"], CHECKED, "review"],
    ["applying", ["name"], CHECKED, "applying"],
    ["applied", ["name"], CHECKED, "applied"],
    ["applied", [], CHECKED, "applied"],
    ["cancelled", ["name"], null, "cancelled"],
    ["failed", [], null, "read_failed"],
    ["failed", ["name"], null, "check_failed"],
    ["failed", ["name"], CHECKED, "apply_failed"],
    ["failed", [], CHECKED, "expired"],
  ] as const)("%s with columns %j, checked %s, is %s", (status, headers, validated_at, stage) => {
    expect(importStage({ status, headers: [...headers], validated_at })).toBe(stage);
  });

  it("knows a cancelled import that had started to write", () => {
    const stopped = { validated_at: CHECKED, error_message: "Stopped.", counts: { create: 4 } };

    expect(cancelledHalfway({ ...stopped, status: "cancelled" })).toBe(true);
    expect(cancelledHalfway({ ...stopped, status: "cancelled", error_message: "" })).toBe(false);
    // A failed check leaves a message too, but nothing was written.
    expect(cancelledHalfway({ ...stopped, status: "cancelled", validated_at: null })).toBe(false);
    expect(cancelledHalfway({ ...stopped, status: "failed" })).toBe(false);
    // The server's own number wins.
    const written = (n: number) =>
      cancelledHalfway({ ...stopped, status: "cancelled", counts: { written: n } });
    expect(written(2)).toBe(true);
    expect(written(0)).toBe(false);
  });

  it("says how many rows were written, when that is known", () => {
    expect(writtenText({ create: 4, written: 2 })).toBe(
      "2 rows were imported before that, and they stay.",
    );
    expect(writtenText({ written: 1 })).toBe("1 row was imported before that, and it stays.");
    expect(writtenText({ written: 0 })).toBe("No row was imported before that.");
    expect(writtenText({ create: 4 })).toBe("The rows that were imported before that stay.");
  });
});

describe("counts in words", () => {
  it("says what will happen, then what happened, and leaves out zeros", () => {
    const counts = { create: 1200, update: 4, unchanged: 0, skip: 1, error: 1, officer_pending: 3 };
    expect(countsText(counts, false)).toBe("1,200 to create, 4 to update, 1 to skip, 1 error");
    expect(countsText(counts, true)).toBe("1,200 created, 4 updated, 1 skipped, 1 error");
    expect(countsText({ unchanged: 2, error: 2 }, false)).toBe("2 with no change, 2 errors");
    expect(countsText({}, false)).toBe("");
  });

  it("knows when every row is an error", () => {
    expect(hasRowsToApply({ create: 0, error: 3 })).toBe(false);
    expect(hasRowsToApply({ unchanged: 1, error: 3 })).toBe(true);
    expect(hasRowsToApply({})).toBe(false);
  });
});

describe("applyConsequences", () => {
  it("says who sees imported people, for one person and for many", () => {
    expect(applyConsequences({ kind: "people", counts: { create: 120 } })).toEqual([
      "This creates 120 accounts. Clubs show these people as members at once, and people who can see a club's member list will see their names.",
      "Nobody gets a message.",
      "An import cannot be undone.",
    ]);
    expect(applyConsequences({ kind: "people", counts: { create: 1 } })[0]).toBe(
      "This creates 1 account. Clubs show this person as a member at once, and people who can see a club's member list will see their name.",
    );
  });

  it("counts the officer seats that wait and the rows that are left out", () => {
    const text = applyConsequences({
      kind: "memberships",
      counts: { create: 5, error: 2, officer_pending: 1 },
    }).join(" ");
    expect(text).toContain("This creates 5 memberships.");
    expect(text).toContain("1 officer seat waits for your approval afterwards.");
    expect(text).toContain("2 rows with an error are left out.");
  });

  it("says so when nothing changes", () => {
    const [first] = applyConsequences({ kind: "clubs", counts: { unchanged: 3 } });
    expect(first).toContain("Nothing is created or updated.");
    const [both] = applyConsequences({ kind: "clubs", counts: { create: 1, update: 2 } });
    expect(both).toContain("This creates 1 club and updates 2 clubs.");
  });
});

describe("columns", () => {
  const columns = [
    { name: "source_id", required: true },
    { name: "name", required: true },
    { name: "slug", required: false },
  ];

  it("finds needed fields without a column, and fields that two columns have", () => {
    expect(missingFields(columns, { ID: "source_id", Title: "", Web: "slug" })).toEqual(["name"]);
    const mapping = { ID: "source_id", Number: "source_id", Title: "name", Other: "", More: "" };
    expect(missingFields(columns, mapping)).toEqual([]);
    expect([...repeatedColumns(Object.keys(mapping), mapping)]).toEqual([["Number", "ID"]]);
  });

  it("finds the column that holds a field", () => {
    expect(columnOf({ "Club name": "name" }, "name")).toBe("Club name");
    expect(columnOf({ "Club name": "name" }, "slug")).toBeNull();
  });
});

describe("rows", () => {
  it("names a row by its name, or by the IDs of a person and a club or event", () => {
    expect(rowTitle({ source_id: "club-1", name: "Chess Circle" })).toBe("Chess Circle");
    expect(rowTitle({ person_source_id: "S-1", club_source_id: "club-1" })).toBe("S-1 in club-1");
    expect(rowTitle({ person_source_id: "S-1", event_source_id: "ev-1" })).toBe("S-1 at ev-1");
    expect(rowTitle({ source_id: "club-1", name: null })).toBe("club-1");
    expect(rowTitle({})).toBe("");
  });

  it("shows a time in the zone of the row, and keeps what it cannot read", () => {
    const time = "2023-10-17T22:00:00Z";
    expect(rowValueText(time, "America/New_York")).toMatch(/6:00|18:00/);
    expect(rowValueText(time, "Mars/Olympus")).toBe(time);
    expect(rowValueText("2023-10-17")).toBe("2023-10-17");
    expect(rowValueText("x".repeat(200))).toHaveLength(121);
  });
});
