import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { PublicInvolvementRecord } from "../../types";
import { RecordDocument } from "./RecordDocument";

const EMPTY: Pick<PublicInvolvementRecord, "badges" | "terms" | "imported"> = {
  badges: [],
  terms: [],
  imported: [],
};
const CLUB = {
  organization_name: "Chess Circle",
  role: "member",
  position_title: "",
  status: "active",
  joined_on: "2023-09-04",
} as const;
const EVENT = {
  title: "Autumn Blitz Tournament",
  club_name: "Chess Circle",
  starts_on: "2023-10-17",
};

describe("RecordDocument imported history", () => {
  it("shows a record that has only imported history, and says that it was not verified", () => {
    render(
      <RecordDocument
        record={{
          ...EMPTY,
          imported: [{ source_label: "CampusGroups", clubs: [CLUB], events: [EVENT] }],
        }}
      />,
    );

    const section = within(screen.getByRole("region", { name: "Imported from CampusGroups" }));
    expect(section.getByText("Autumn Blitz Tournament")).toBeVisible();
    expect(section.getByText(/^Member · Joined /)).toBeVisible();
    expect(section.getByText(/Engage did not verify it/)).toBeVisible();
    expect(screen.queryByText("Nothing on the record yet")).toBeNull();
    expect(document.body).not.toHaveTextContent(/checked in|check-in/i);
  });

  it("names history without a known system, and leaves out lists that are empty", () => {
    render(
      <RecordDocument
        record={{ ...EMPTY, imported: [{ source_label: "", clubs: [], events: [EVENT] }] }}
      />,
    );

    expect(screen.getByRole("region", { name: "Imported from another system" })).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Clubs" })).toBeNull();
  });

  it("is empty without any history", () => {
    render(<RecordDocument record={EMPTY} />);
    expect(screen.getByText("Nothing on the record yet")).toBeVisible();
  });
});
