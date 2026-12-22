import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "../../lib/api";
import { campusToday, formatDay } from "../../lib/reportRanges";
import { renderWithProviders } from "../../test/render";
import type {
  Membership,
  OfficerPosition,
  Organization,
  PublicMember,
  Term,
  UserMe,
} from "../../types";
import { AppointOfficerSheet, type AppointTarget } from "./AppointOfficerSheet";

/** Returns the calendar day `days` from today, as YYYY-MM-DD. */
function dayFromToday(days: number): string {
  const date = new Date();
  date.setDate(date.getDate() + days);
  return campusToday(null, date);
}

const CLUB = { id: "club-1", slug: "robotics", name: "Robotics Society" } as Organization;
const THIS_TERM_ENDS = dayFromToday(60);
const TERMS: Term[] = [
  {
    id: "past",
    name: "Last term",
    starts_on: dayFromToday(-200),
    ends_on: dayFromToday(-40),
    is_current: false,
  },
  {
    id: "current",
    name: "This term",
    starts_on: dayFromToday(-39),
    ends_on: THIS_TERM_ENDS,
    is_current: true,
  },
  {
    id: "next",
    name: "Next term",
    starts_on: dayFromToday(61),
    ends_on: dayFromToday(150),
    is_current: false,
  },
];

function person(id: string, name: string, changes: Partial<PublicMember> = {}): PublicMember {
  return {
    id,
    role: "member",
    created_at: "2026-09-01T00:00:00Z",
    user: { display_name: name, email: `${id}@campus.edu` } as UserMe,
    ...changes,
  };
}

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

const TREASURER = seat("treasurer", "Treasurer");
const PRESIDENT = seat("president", "President", {
  is_primary_contact: true,
  can_appoint: false,
  holders: [{ membership_id: "ava", display_name: "Ava Hall", term_id: null, ends_on: null }],
});
const SAM = person("sam", "Sam Lee");
const AVA = person("ava", "Ava Hall", { role: "officer", officer_title: "President" });

const getMembers = vi.spyOn(api.organizations, "getMembers");
const appointOfficer = vi.spyOn(api.organizations, "appointOfficer");
const getPositions = vi.spyOn(api.organizations, "getOfficerPositions");
const listTerms = vi.spyOn(api.terms, "list");

/** Opens the sheet without waiting for its data. */
function renderSheet(target: AppointTarget) {
  const onClose = vi.fn();
  const onAppointed = vi.fn();
  renderWithProviders(
    <AppointOfficerSheet
      organization={CLUB}
      target={target}
      onClose={onClose}
      onAppointed={onAppointed}
    />,
  );
  return { onClose, onAppointed, user: userEvent.setup() };
}

/** Opens the sheet and waits for its form. */
async function open(target: AppointTarget) {
  const sheet = renderSheet(target);
  await screen.findByLabelText("Position");
  return sheet;
}

const appointButton = (): HTMLElement => screen.getByRole("button", { name: "Appoint" });
const lastDay = (): HTMLElement => screen.getByLabelText(/^Last day/);

describe("AppointOfficerSheet", () => {
  beforeEach(() => {
    getMembers.mockResolvedValue([AVA, SAM]);
    getPositions.mockResolvedValue([PRESIDENT, TREASURER]);
    listTerms.mockResolvedValue(TERMS);
    appointOfficer.mockResolvedValue({} as Membership);
  });
  afterEach(() => {
    for (const call of [getMembers, getPositions, listTerms, appointOfficer]) call.mockReset();
  });

  it("fills a vacant position for the current term once a member is chosen", async () => {
    const { user, onAppointed, onClose } = await open({ position: TREASURER });
    expect(lastDay()).toHaveValue(THIS_TERM_ENDS);
    expect(screen.getByLabelText("Position")).toHaveDisplayValue("Treasurer");
    expect(screen.getByText(`Treasurer · ${CLUB.name}`)).toBeInTheDocument();

    await user.click(await screen.findByRole("button", { name: /Sam Lee/ }));
    expect(screen.getByRole("button", { name: "Change Sam Lee" })).toHaveFocus();
    await user.click(appointButton());

    // The last day is the term's own, so the seat keeps following the term.
    expect(appointOfficer).toHaveBeenCalledWith("club-1", "sam", {
      positionId: "treasurer",
      title: "Treasurer",
      termId: "current",
      endsOn: null,
    });
    await waitFor(() => expect(onAppointed).toHaveBeenCalledWith("Sam Lee is now Treasurer."));
    expect(onClose).toHaveBeenCalled();
  });

  it("gives the day the term ends, and points it out when that is within 14 days", async () => {
    const endsSoon = { ...TERMS[1], ends_on: dayFromToday(14) } as Term;
    const endsLater = { ...TERMS[2], ends_on: dayFromToday(15) } as Term;
    listTerms.mockResolvedValue([endsSoon, endsLater]);
    const { user } = await open({ position: TREASURER });
    const term = screen.getByLabelText("Term");
    const hint = (day: string) =>
      `Leave empty to end the seat with the term, on ${formatDay(day)}.`;

    expect(lastDay()).toHaveAccessibleDescription(hint(endsSoon.ends_on));
    expect(term).toHaveAccessibleDescription(
      `This term ends soon, on ${formatDay(endsSoon.ends_on)}. For a longer seat, choose a later term or last day.`,
    );

    await user.selectOptions(term, "Next term");
    expect(lastDay()).toHaveAccessibleDescription(hint(endsLater.ends_on));
    expect(term).not.toHaveAccessibleDescription();
  });

  it.each([
    ["positions", getPositions],
    ["terms", listTerms],
  ])(
    "offers no form until the %s have loaded, and loads them again on request",
    async (_, call) => {
      // A form without them would appoint someone to no position, or to a seat with no last day.
      call.mockReturnValueOnce(new Promise<never>(() => {}));
      const { unmount } = renderWithProviders(
        <AppointOfficerSheet
          organization={CLUB}
          target={{ member: SAM }}
          onClose={() => {}}
          onAppointed={() => {}}
        />,
      );
      expect(await screen.findByText("Loading positions and terms")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Appoint" })).not.toBeInTheDocument();
      unmount();

      call.mockRejectedValueOnce(new Error("offline"));
      const { user } = renderSheet({ member: SAM });
      expect(await screen.findByRole("alert")).toHaveTextContent("did not load");
      expect(screen.queryByRole("button", { name: "Appoint" })).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Try again" }));

      expect(await screen.findByRole("button", { name: "Appoint" })).toBeInTheDocument();
      expect(lastDay()).toHaveValue(THIS_TERM_ENDS);
    },
  );

  it("gives a member a title of their own with another last day", async () => {
    const { user } = await open({ member: SAM });
    expect(lastDay()).toHaveValue(THIS_TERM_ENDS);
    const term = screen.getByLabelText("Term");
    expect(within(term).queryByRole("option", { name: "Last term" })).not.toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Position"), "Other title");
    await user.type(screen.getByLabelText(/^Title/), " Webmaster ");
    await user.selectOptions(term, "Next term");
    expect(lastDay()).toHaveValue(dayFromToday(150));
    await user.clear(lastDay());
    await user.type(lastDay(), dayFromToday(90));
    await user.click(appointButton());

    expect(appointOfficer).toHaveBeenCalledWith("club-1", "sam", {
      positionId: null,
      title: "Webmaster",
      termId: "next",
      endsOn: dayFromToday(90),
    });
  });

  it("searches on the server from the second character", async () => {
    const { user } = await open({ position: TREASURER });
    const search = screen.getByLabelText("Member");
    await screen.findByRole("button", { name: /Sam Lee/ });
    getMembers.mockResolvedValue([]);

    await user.type(search, "z");
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(getMembers).toHaveBeenCalledTimes(1);

    await user.type(search, "o");
    expect(await screen.findByText('No members match "zo".')).toBeInTheDocument();
    expect(getMembers).toHaveBeenLastCalledWith("robotics", undefined, "zo");
  });

  it("asks for a member before it sends anything", async () => {
    const { user } = await open({ position: TREASURER });
    await screen.findByRole("button", { name: /Sam Lee/ });

    await user.click(appointButton());

    expect(screen.getByText("Choose a member from the list.")).toBeInTheDocument();
    expect(screen.getByLabelText("Member")).toHaveFocus();
    expect(appointOfficer).not.toHaveBeenCalled();
  });

  it("leaves out the seat a primary contact may not change, and whoever holds it", async () => {
    await open({ position: TREASURER });
    await screen.findByRole("button", { name: /Sam Lee/ });

    expect(screen.queryByRole("button", { name: /Ava Hall/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: /President/ })).not.toBeInTheDocument();
  });

  it("says when the member or the position already has a seat", async () => {
    getPositions.mockResolvedValue([{ ...PRESIDENT, can_appoint: true }]);
    const { user } = await open({
      member: person("kit", "Kit Diaz", { role: "officer" }),
    });

    expect(screen.getByText(/Already an officer/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Position"), "President (held)");
    expect(screen.getByText(/^Held by Ava Hall\./)).toBeInTheDocument();
  });

  it("lists at most 20 people and says how to find the rest", async () => {
    getMembers.mockResolvedValue(
      Array.from({ length: 30 }, (_, index) => person(`p${index}`, `Person ${index}`)),
    );
    await open({ position: TREASURER });

    expect(
      await screen.findByText("Showing 20 of 30 members. Search to find others."),
    ).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(20);
  });

  it("shows an email address for a member without a name", async () => {
    getMembers.mockResolvedValue([person("kit", "")]);
    const { user } = await open({ position: TREASURER });

    await user.click(await screen.findByRole("button", { name: "kit@campus.edu" }));

    expect(screen.getByRole("button", { name: "Change kit@campus.edu" })).toBeInTheDocument();
  });

  it("closes at once when nothing was changed", async () => {
    const { user, onClose } = await open({ member: SAM });

    await user.keyboard("{Escape}");

    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("asks before it discards changes, and keeps them when the user goes on", async () => {
    const { user, onClose } = await open({ member: SAM });
    await user.selectOptions(screen.getByLabelText("Position"), "Treasurer");

    await user.keyboard("{Escape}");
    expect(screen.getByText("Discard your changes?")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Keep editing" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Keep editing" }));
    expect(screen.getByLabelText("Position")).toHaveDisplayValue("Treasurer");
    expect(onClose).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("shows the server's reason and stays open when the appointment is refused", async () => {
    appointOfficer.mockRejectedValue(
      new ApiError(403, undefined, undefined, "You cannot change your own seat. Ask campus staff."),
    );
    const { user, onClose } = await open({ member: SAM });
    await user.selectOptions(screen.getByLabelText("Position"), "Treasurer");

    await user.click(appointButton());

    expect(await screen.findByRole("alert")).toHaveTextContent("You cannot change your own seat.");
    expect(onClose).not.toHaveBeenCalled();
  });
});
