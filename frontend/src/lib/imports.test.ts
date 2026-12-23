import { describe, expect, it } from "vitest";
import { makeBatch } from "../test/imports";
import type { ImportRow } from "../types";
import {
  applyConsequences,
  cancelledHalfway,
  columnOf,
  countsText,
  existingPeopleText,
  hasRowsToApply,
  importStage,
  missingFields,
  repeatedColumns,
  resultTone,
  rowMatches,
  rowTitle,
  rowValueText,
  skippedText,
  stageLabel,
  valueLabel,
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
    expect(cancelledHalfway({ status: "cancelled", counts: { create: 4, written: 2 } })).toBe(true);
    expect(cancelledHalfway({ status: "cancelled", counts: { written: 0 } })).toBe(false);
    // It was cancelled before its rows were checked.
    expect(cancelledHalfway({ status: "cancelled", counts: {} })).toBe(false);
    expect(cancelledHalfway({ status: "failed", counts: { written: 2 } })).toBe(false);
  });

  it("says how many rows were written", () => {
    expect(writtenText({ create: 4, written: 2 })).toBe("2 rows were imported, and they stay.");
    expect(writtenText({ written: 1 })).toBe("1 row was imported, and it stays.");
    expect(writtenText({ written: 0 })).toBe("No row was imported.");
    expect(writtenText({})).toBe("No row was imported.");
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

describe("the result of an import", () => {
  it.each([
    [{ create: 2, written: 2, error: 0 }, "success", "Imported"],
    [{ unchanged: 5, written: 0 }, "success", "Imported"],
    [{ create: 2, written: 2, error: 1 }, "warning", "Imported with errors"],
    [{ unchanged: 1, written: 0, error: 20000 }, "danger", "Nothing imported"],
  ] as const)("%j is a %s, called %s", (counts, tone, label) => {
    expect(resultTone(counts)).toBe(tone);
    expect(stageLabel({ ...makeBatch({ status: "applied" }), counts })).toBe(label);
  });
});

describe("applyConsequences", () => {
  it("says that people are in no club yet, for one person and for many", () => {
    expect(applyConsequences({ kind: "people", counts: { create: 120 } })).toEqual([
      "This creates 120 accounts. These people appear in clubs when you import the memberships.",
      "Nobody gets a message.",
      "An import cannot be undone.",
    ]);
    expect(applyConsequences({ kind: "people", counts: { create: 1 } })[0]).toBe(
      "This creates 1 account. This person appears in clubs when you import the memberships.",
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

  it("asks to compare the names of people who have an account already", () => {
    const advice =
      "2 people have an account already. Compare the names, because a later file cannot correct a wrong sign-in ID.";
    expect(applyConsequences({ kind: "people", counts: { create: 3, unchanged: 2 } })).toContain(
      advice,
    );
    const onlyKnown = applyConsequences({ kind: "people", counts: { unchanged: 2 } });
    expect(onlyKnown.slice(0, 2)).toEqual([
      "No account is created. Engage connects the IDs in this file with the accounts that these people have, and the memberships need that.",
      advice,
    ]);
    expect(existingPeopleText({ kind: "people", counts: { unchanged: 1 } })).toMatch(
      /^1 person has an account already/,
    );
    expect(existingPeopleText({ kind: "clubs", counts: { unchanged: 2 } })).toBeNull();
  });

  it("says how many rows are skipped and why", () => {
    expect(applyConsequences({ kind: "clubs", counts: { create: 1, skip: 3000 } })).toContain(
      "3,000 rows are skipped, because Engage keeps what it has. Each one says why.",
    );
    expect(skippedText({ skip: 1 })).toBe(
      "1 row is skipped, because Engage keeps what it has. It says why.",
    );
    expect(skippedText({ skip: 0 })).toBeNull();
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
  const row = (extra: Partial<ImportRow>): ImportRow => ({
    row_number: 2,
    action: "create",
    values: {},
    errors: [],
    changed: [],
    matches: {},
    applied_at: null,
    ...extra,
  });
  const title = (values: ImportRow["values"], matches: ImportRow["matches"] = {}) =>
    rowTitle(row({ values, matches }));

  it("names a row by its name, or by the IDs of a person and a club or event", () => {
    expect(title({ source_id: "club-1", name: "Chess Circle" })).toBe("Chess Circle");
    expect(title({ person_source_id: "S-1", club_source_id: "club-1" })).toBe("S-1 in club-1");
    expect(title({ person_source_id: "S-1", event_source_id: "ev-1" })).toBe("S-1 at ev-1");
    expect(title({ source_id: "club-1", name: null })).toBe("club-1");
    expect(title({})).toBe("");
  });

  it("adds the names that Engage has for the IDs", () => {
    const names = { person: "Amara Obi", club: "Chess", event: "Blitz" };
    expect(title({ person_source_id: "101", club_source_id: "1" }, names)).toBe(
      "101, Amara Obi in 1, Chess",
    );
    expect(title({ person_source_id: "101", event_source_id: "9" }, names)).toBe(
      "101, Amara Obi at 9, Blitz",
    );
    expect(title({ person_source_id: "101", club_source_id: "1" }, { club: "Chess" })).toBe(
      "101 in 1, Chess",
    );
  });

  it("says which record of Engage a row is about", () => {
    const chess = { values: { name: "Chess" }, matches: { club: "Chess" } };
    expect(rowMatches("clubs", row({ ...chess, action: "update" }))).toEqual([
      "Now in Engage: Chess",
    ]);
    expect(rowMatches("clubs", row({ ...chess, action: "unchanged" }))).toEqual([]);
    expect(rowMatches("clubs", row({ ...chess, action: "update", applied_at: "x" }))).toEqual([]);
    expect(
      rowMatches("clubs", row({ ...chess, action: "unchanged", matches: { club: "Film" } })),
    ).toEqual(["Now in Engage: Film"]);
    expect(
      rowMatches(
        "events",
        row({
          action: "update",
          values: { title: "Blitz", club_source_id: "1" },
          matches: { event: "Autumn Blitz", club: "Chess" },
        }),
      ),
    ).toEqual(["Now in Engage: Autumn Blitz", "Club: 1, Chess"]);
    expect(rowMatches("memberships", row({ matches: { club: "Chess", person: "A" } }))).toEqual([]);
  });

  it("says whose sign-in ID a person has when the name in the file is another one", () => {
    const values = { subject: "1001", display_name: "Jordan C." };
    expect(rowMatches("people", row({ values, matches: { person: "Amara Obi" } }))).toEqual([
      "This sign-in ID belongs to Amara Obi in Engage.",
    ]);
    expect(rowMatches("people", row({ values, matches: { person: "Jordan C." } }))).toEqual([]);
    expect(rowMatches("people", row({ values }))).toEqual([]);
  });

  it("says what a value became and from which column", () => {
    const mapping = { Login: "subject", Notes: "" };
    expect(valueLabel(mapping, "subject")).toBe("Sign-in ID (column: Login)");
    expect(valueLabel(mapping, "timezone")).toBe("Time zone (timezone)");
  });

  it("shows a time in the zone of the row with its name, and keeps what it cannot read", () => {
    const time = "2023-10-17T22:00:00Z";
    expect(rowValueText(time, "America/New_York")).toMatch(/(6:00|18:00).*\(America\/New_York\)$/);
    expect(rowValueText(time, "Mars/Olympus")).toBe(time);
    // Without a zone it stays as the file has it, and not in the zone of the browser.
    expect(rowValueText(time)).toBe("2023-10-17 22:00 UTC");
    expect(rowValueText("2023-10-17T17:52:00-04:00")).toBe("2023-10-17 17:52 -04:00");
    expect(rowValueText("2023-10-17T17:52:00")).toBe("2023-10-17 17:52");
    expect(rowValueText("2023-10-17")).toBe("2023-10-17");
    expect(rowValueText("x".repeat(200))).toHaveLength(121);
  });
});
