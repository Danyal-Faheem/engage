import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Organization, PublicMember } from "../../types";
import { ClubMembersPanel } from "./ClubMembersPanel";
import { ClubOverview } from "./ClubOverview";

/** A member as the API sends one. Only managers of the club receive `has_signed_in`. */
function member(id: string, has_signed_in?: boolean): PublicMember {
  return {
    id,
    display_name: id,
    role: "member",
    created_at: "2026-10-05T10:00:00Z",
    has_signed_in,
  } as PublicMember;
}

const PEOPLE = [member("Imported", false), member("Active", true), member("Unknown")];

describe("members who have not signed in yet", () => {
  it("are marked in the member list, and nobody else is", () => {
    render(
      <ClubMembersPanel
        active={PEOPLE}
        removed={[]}
        isLoadingRemoved={false}
        updatingId={null}
        onUpdate={() => {}}
      />,
    );

    expect(screen.getAllByText("Not signed in yet")).toHaveLength(1);
    expect(screen.getByText("Not signed in yet").closest("li")).toHaveTextContent("Imported");
  });

  it("are marked in the list of officers, which the member list leaves out", () => {
    render(
      <ClubOverview
        organization={{ name: "Chess Circle", description: "" } as Organization}
        officers={PEOPLE}
        isLoadingOfficers={false}
        showTermEnd
      />,
    );

    expect(screen.getAllByText("Not signed in yet")).toHaveLength(1);
    expect(screen.getByText("Not signed in yet").closest("li")).toHaveTextContent("Imported");
  });
});
