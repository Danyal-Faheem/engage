import type { ImportBatch, ImportChoices, ImportedSeat } from "../types";

/** What the server offers for an import: two kinds of file, one earlier system, one sign-in. */
export const IMPORT_CHOICES: ImportChoices = {
  kinds: [
    {
      kind: "clubs",
      columns: [
        { name: "source_id", required: true },
        { name: "name", required: true },
        { name: "category", required: false },
      ],
    },
    {
      kind: "people",
      columns: [
        { name: "source_id", required: true },
        { name: "subject", required: true },
        { name: "display_name", required: true },
      ],
    },
  ],
  sources: [{ source_key: "campusgroups", source_label: "CampusGroups" }],
  login_providers: [{ id: "provider-1", name: "Campus login" }],
  lti_registrations: [{ id: "platform-1", name: "Campus LMS" }],
  campus_time_zone: "America/New_York",
};

/**
 * An import of clubs whose rows were checked, unless a test says otherwise.
 *
 * @param extra - Fields to change.
 * @returns The import as the API sends it.
 */
export function makeBatch(extra: Partial<ImportBatch> = {}): ImportBatch {
  return {
    id: "batch-1",
    kind: "clubs",
    source_key: "campusgroups",
    source_label: "CampusGroups",
    sign_in_name: "",
    original_filename: "clubs.csv",
    status: "validated",
    headers: ["Club ID", "Club name", "Founded"],
    mapping: { "Club ID": "source_id", "Club name": "name" },
    counts: {
      create: 2,
      update: 0,
      unchanged: 0,
      skip: 0,
      error: 1,
      officer_pending: 0,
      written: 0,
      remarks: 0,
    },
    error_message: "",
    created_by_name: "Dana Petrova",
    created_at: "2026-10-05T10:00:00Z",
    validated_at: "2026-10-05T10:30:00Z",
    applied_at: null,
    finished_at: null,
    ...extra,
  };
}

/**
 * An officer seat that waits, unless a test says otherwise.
 *
 * @param id - The seat's id.
 * @param extra - Fields to change.
 * @returns The seat as the API sends it.
 */
export function makeSeat(id: number, extra: Partial<ImportedSeat> = {}): ImportedSeat {
  return {
    id,
    organization: { id: "club-1", name: "Chess Circle", slug: "chess-circle" } as never,
    member_name: `Person ${id}`,
    has_signed_in: true,
    source_label: "CampusGroups",
    officer_title: "President",
    term_name: "Spring 2027",
    ends_on: "2027-05-31",
    outcome: "pending",
    skip_reason: "",
    ...extra,
  };
}
