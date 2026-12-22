import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../../lib/api";
import { renderWithProviders } from "../../test/render";
import type { Membership, OfficerPosition, Organization, PublicMember, UserMe } from "../../types";
import { OfficerPositionsPanel, type OfficerPositionsPanelProps } from "./OfficerPositionsPanel";

const CLUB = { id: "club-1", slug: "robotics", name: "Robotics Society" } as Organization;
const SAM = {
  membership_id: "sam",
  display_name: "Sam Lee",
  term_id: null,
  ends_on: "2027-05-31",
};

function seat(id: string, title: string, changes: Partial<OfficerPosition> = {}): OfficerPosition {
  return {
    id,
    title,
    sort: 0,
    is_primary_contact: false,
    handover_notes: "",
    held_by_me: false,
    can_appoint: true,
    holders: [],
    ...changes,
  };
}

const getPositions = vi.spyOn(api.organizations, "getOfficerPositions");
const endOfficerSeat = vi.spyOn(api.organizations, "endOfficerSeat");
vi.spyOn(api.organizations, "getMembers").mockResolvedValue([]);
vi.spyOn(api.terms, "list").mockResolvedValue([]);

function show(positions: OfficerPosition[], props: Partial<OfficerPositionsPanelProps> = {}) {
  getPositions.mockResolvedValue(positions);
  renderWithProviders(
    <OfficerPositionsPanel
      organization={CLUB}
      isStaff={false}
      canAppoint
      officers={[]}
      nominee={null}
      onNomineeDone={() => {}}
      {...props}
    />,
  );
  return userEvent.setup();
}

describe("OfficerPositionsPanel", () => {
  afterEach(() => {
    getPositions.mockReset();
    endOfficerSeat.mockReset();
  });

  it("says who holds each position and until when, or that it is vacant", async () => {
    const nameless = { ...SAM, membership_id: "x", display_name: "", ends_on: null };
    show([
      seat("president", "President", { holders: [SAM, nameless] }),
      seat("treasurer", "Treasurer"),
    ]);

    expect(await screen.findByText("Held by Sam Lee until 31 May 2027")).toBeInTheDocument();
    expect(screen.getByText("Held by a member with no name")).toBeInTheDocument();
    expect(screen.getByText("Vacant")).toBeInTheDocument();
  });

  it("shows no seat controls to an officer who may not appoint", async () => {
    show(
      [
        seat("president", "President", { holders: [SAM], can_appoint: false }),
        seat("treasurer", "Treasurer", { can_appoint: false }),
      ],
      {
        canAppoint: false,
        officers: [{ id: "kit", role: "officer", created_at: "2026-09-01T00:00:00Z" }],
      },
    );

    expect(await screen.findByText("Held by Sam Lee until 31 May 2027")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^(Appoint|End seat)/ })).not.toBeInTheDocument();
    expect(screen.queryByText("Officers without a position")).not.toBeInTheDocument();
  });

  it("gives a primary contact controls for the other seats only", async () => {
    show([
      seat("president", "President", { holders: [SAM], can_appoint: false }),
      seat("treasurer", "Treasurer"),
    ]);

    expect(await screen.findByRole("button", { name: "Appoint to Treasurer" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^End seat/ })).not.toBeInTheDocument();
  });

  it("says that only staff can appoint while the primary contact seat is vacant", async () => {
    show([seat("treasurer", "Treasurer", { can_appoint: false })], {
      canAppoint: false,
      organization: { ...CLUB, needs_primary_contact: true },
    });

    expect(
      await screen.findByText(
        "Only staff can appoint officers until the primary contact seat is filled.",
      ),
    ).toBeInTheDocument();
  });

  it("ends a seat after a confirmation, then moves focus to the result", async () => {
    endOfficerSeat.mockResolvedValue({} as Membership);
    const user = show([seat("treasurer", "Treasurer", { holders: [SAM] })]);
    await user.click(await screen.findByRole("button", { name: "End seat of Sam Lee, Treasurer" }));
    const dialog = screen.getByRole("dialog", { name: "End this seat?" });
    expect(dialog).toHaveTextContent(
      "Sam Lee loses officer access now and stays a member. Their seat history is kept.",
    );
    expect(endOfficerSeat).not.toHaveBeenCalled();

    getPositions.mockResolvedValue([seat("treasurer", "Treasurer")]);
    await user.click(within(dialog).getByRole("button", { name: "End seat" }));

    expect(endOfficerSeat).toHaveBeenCalledWith("club-1", "sam");
    expect(await screen.findByText("Vacant")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() =>
      expect(document.activeElement).toHaveTextContent("Sam Lee is no longer an officer."),
    );
  });

  it("lists officers who hold no position, so their seats can be ended too", async () => {
    const officer: PublicMember = {
      id: "kit",
      role: "officer",
      officer_title: "Founder",
      term_ends_on: null,
      created_at: "2026-09-01T00:00:00Z",
      user: { display_name: "Kit Diaz" } as UserMe,
    };
    const seated: PublicMember = { ...officer, id: "sam", officer_title: "Treasurer" };
    const nameless: PublicMember = {
      ...officer,
      id: "x",
      officer_title: "",
      user: { display_name: "", email: null } as UserMe,
    };
    const user = show([seat("treasurer", "Treasurer", { holders: [SAM] })], {
      officers: [officer, seated, nameless],
    });

    const others = await screen.findByRole("list", { name: "Officers without a position" });
    expect(within(others).getAllByRole("listitem")).toHaveLength(2);
    expect(within(others).getByText("Kit Diaz, Founder")).toBeInTheDocument();
    expect(
      within(others).getByRole("button", { name: "End seat of Kit Diaz, Founder" }),
    ).toBeInTheDocument();
    await user.click(
      within(others).getByRole("button", { name: "End seat of a member with no name" }),
    );
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "This person loses officer access now and stays a member.",
    );
  });
});
