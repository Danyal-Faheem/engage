import { describe, expect, it } from "vitest";
import type { Organization } from "../types";
import { clubChecklist } from "./clubChecklist";

/**
 * A club with nothing filled in beyond what the API always returns.
 *
 * @param overrides - Fields to set on the club.
 * @returns The organization.
 */
function club(overrides: Partial<Organization> = {}): Organization {
  return {
    id: "club-1",
    slug: "robotics-society",
    name: "Robotics",
    tagline: "",
    category: "engineering_tech",
    logo_url: "",
    member_count: 3,
    ...overrides,
  };
}

describe("clubChecklist", () => {
  it("lists the six items in order, with none done for an empty club", () => {
    const checklist = clubChecklist(club(), false);

    expect(checklist.items.map((item) => item.label)).toEqual([
      "Add a logo",
      "Add a cover picture",
      "Describe what the club does",
      "Say when you meet",
      "Add a contact email",
      "Schedule an upcoming event",
    ]);
    expect(checklist.done).toBe(0);
    expect(checklist.total).toBe(6);
    expect(checklist.items.map((item) => item.action)).toEqual([
      "edit",
      "edit",
      "edit",
      "edit",
      "edit",
      "create-event",
    ]);
  });

  it("marks an item done when its field holds text", () => {
    const checklist = clubChecklist(
      club({
        logo_url: "https://cdn.example.org/logo.png",
        cover_image_url: "https://cdn.example.org/cover.jpg",
        description: "Builds rovers.",
        meeting_info: "Tuesdays, 6 pm, Lab 101",
        contact_email: "robotics@example.edu",
      }),
      false,
    );

    expect(checklist.done).toBe(5);
    expect(checklist.items.at(-1)?.done).toBe(false);
  });

  it("counts a field that holds only spaces as not done", () => {
    const checklist = clubChecklist(club({ description: "   ", meeting_info: "\n" }), false);

    expect(checklist.items.find((item) => item.id === "description")?.done).toBe(false);
    expect(checklist.items.find((item) => item.id === "meeting")?.done).toBe(false);
  });

  it("marks the event item done only when the club has an upcoming event", () => {
    const event = clubChecklist(club(), true).items.find((item) => item.id === "event");

    expect(event?.done).toBe(true);
    expect(clubChecklist(club(), true).done).toBe(1);
  });

  it("reports a complete page as done of total", () => {
    const checklist = clubChecklist(
      club({
        logo_url: "https://cdn.example.org/logo.png",
        cover_image_url: "https://cdn.example.org/cover.jpg",
        description: "Builds rovers.",
        meeting_info: "Tuesdays",
        contact_email: "robotics@example.edu",
      }),
      true,
    );

    expect(checklist.done).toBe(checklist.total);
  });

  it("counts a saved meeting time as one more item done", () => {
    const before = clubChecklist(club(), false).done;
    const after = clubChecklist(club({ meeting_info: "Tuesdays, 6 pm" }), false).done;

    expect(after).toBe(before + 1);
  });
});
