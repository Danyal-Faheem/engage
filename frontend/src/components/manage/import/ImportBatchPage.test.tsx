import { onlineManager } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { IMPORT_POLL_MS } from "../../../hooks/useImports";
import { IMPORT_CHOICES, makeBatch } from "../../../test/imports";
import { renderWithProviders } from "../../../test/render";
import type { ImportBatch, ImportRow } from "../../../types";
import { ImportBatchPage } from "./ImportBatchPage";

/** What the server has, what it refuses, and the requests that the page sent. */
let batch: ImportBatch;
let rows: ImportRow[];
let refusal: { status: number; body: unknown } | null;
/** Whether a step reaches the server but its answer does not come back. */
let isAnswerLost: boolean;
let requests: { method: string; path: string; body: unknown }[];

/** The status that a step leads to. */
const AFTER_STEP: Record<string, Partial<ImportBatch>> = {
  mapping: { status: "validating", validated_at: null },
  apply: { status: "applying", error_message: "" },
  reread: { status: "reading", error_message: "" },
  cancel: { status: "cancelled", error_message: "" },
};

/** An import that is done, with one error. */
const APPLIED: Partial<ImportBatch> = {
  status: "applied",
  counts: { create: 2, error: 1, written: 2 },
  applied_at: "2026-10-05T11:00:00Z",
};

function stubApi(): void {
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const { pathname, search } = new URL(url, "http://engage.test");
    const method = init.method ?? "GET";
    const path = `${pathname}${search}`.replace("/api/v1/imports/", "");
    if (!onlineManager.isOnline()) throw new TypeError("Failed to fetch");
    requests.push({ method, path, body: init.body ? JSON.parse(String(init.body)) : null });
    if (refusal && (method !== "GET" || refusal.status >= 500)) {
      return Response.json(refusal.body, { status: refusal.status });
    }
    if (path === "choices/") return Response.json(IMPORT_CHOICES);
    if (path.startsWith("seats/")) return Response.json({ count: 0, next: null, results: [] });
    if (path.includes("/rows/")) {
      return Response.json({ count: rows.length, next: null, results: rows });
    }
    if (method !== "GET") {
      const step = path.split("/")[1] ?? "";
      batch = { ...batch, ...AFTER_STEP[step] };
      if (isAnswerLost) throw new TypeError("Failed to fetch");
      return Response.json(batch, { status: 202 });
    }
    return Response.json(batch);
  });
}

function open(extra: Partial<ImportBatch>): void {
  batch = makeBatch(extra);
  renderWithProviders(<ImportBatchPage batchId="batch-1" />);
}

/** The requests that change something, as "METHOD path". */
function writes(): string[] {
  return requests.filter(({ method }) => method !== "GET").map((r) => `${r.method} ${r.path}`);
}

/** How often the page asked for the import itself. */
function polls(): number {
  return requests.filter(({ path }) => path === "batch-1/").length;
}

beforeEach(() => {
  requests = [];
  refusal = null;
  isAnswerLost = false;
  rows = [
    {
      row_number: 4,
      action: "error",
      values: { source_id: "club-103" },
      errors: [{ field: "name", code: "required", message: "This field is required." }],
      changed: [],
      matches: {},
      applied_at: null,
    },
  ];
  stubApi();
});

afterEach(() => {
  onlineManager.setOnline(true);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("choosing the columns", () => {
  const uploaded = { status: "uploaded", validated_at: null, counts: {} } as const;

  it("fills in the suggestion and sends the columns, with the ones that are left out", async () => {
    open(uploaded);

    expect(await screen.findByLabelText("Club ID")).toHaveValue("source_id");
    expect(screen.getByLabelText("Club name")).toHaveValue("name");
    expect(screen.getByLabelText("Founded")).toHaveValue("");
    await userEvent.click(screen.getByRole("button", { name: "Check the rows" }));

    expect(await screen.findByText("Checking the rows")).toBeVisible();
    expect(requests.find(({ method }) => method === "PUT")).toMatchObject({
      path: "batch-1/mapping/",
      body: { mapping: { "Club ID": "source_id", "Club name": "name", Founded: "" } },
    });
  });

  it("names the needed fields without a column, and sends nothing", async () => {
    open({ ...uploaded, mapping: { "Club ID": "source_id" } });

    await userEvent.click(await screen.findByRole("button", { name: "Check the rows" }));

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Fix 1 field to continue");
    expect(alert).toHaveTextContent("Name (name): Choose a column for it.");
    const needed = within(screen.getByRole("region", { name: "Needed fields" }));
    expect(needed.getByText(/Name \(name\): no column chosen/).closest("li")).toHaveFocus();
    expect(writes()).toEqual([]);

    await userEvent.selectOptions(screen.getByLabelText("Club name"), "name");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(needed.getByText("Club name")).toBeVisible();
  });

  it("puts the message at the second column when two have the same field", async () => {
    open(uploaded);

    await userEvent.selectOptions(await screen.findByLabelText("Founded"), "name");
    await userEvent.click(screen.getByRole("button", { name: "Check the rows" }));

    const founded = screen.getByLabelText("Founded");
    expect(founded).toHaveFocus();
    expect(founded).toHaveAccessibleDescription(
      'The column "Club name" has this field too. Choose another field for one of them.',
    );
    expect(screen.getByLabelText("Club name")).toBeValid();
    expect(writes()).toEqual([]);
  });

  it("asks before it cancels, and does not check the rows", async () => {
    open(uploaded);

    await userEvent.click(await screen.findByRole("button", { name: "Cancel import" }));
    const dialog = screen.getByRole("dialog", { name: "Cancel this import?" });
    expect(dialog).toHaveTextContent("Nothing was imported");
    expect(writes()).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel import" }));

    expect(await screen.findByText("Nothing was imported from this file")).toBeVisible();
    expect(writes()).toEqual(["POST batch-1/cancel/"]);
  });

  it("shows why the server refused the columns", async () => {
    refusal = { status: 400, body: { mapping: ["One of these fields does not exist."] } };
    open(uploaded);

    await userEvent.click(await screen.findByRole("button", { name: "Check the rows" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "One of these fields does not exist.",
    );
  });
});

describe("the steps of an import", () => {
  it("asks for the state only while a job runs, and goes on by itself", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    open({ status: "validating", validated_at: null, counts: {} });
    expect(await screen.findByText("Checking the rows")).toBeVisible();

    const before = polls();
    await act(() => vi.advanceTimersByTimeAsync(IMPORT_POLL_MS));
    expect(polls()).toBe(before + 1);

    batch = makeBatch();
    await act(() => vi.advanceTimersByTimeAsync(IMPORT_POLL_MS));
    expect(await screen.findByRole("heading", { name: "Review the rows" })).toBeVisible();
    const after = polls();
    await act(() => vi.advanceTimersByTimeAsync(IMPORT_POLL_MS * 5));
    expect(polls()).toBe(after);
  });

  it("asks less often after a failed request, and goes on when the server is back", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    open({ status: "applying" });
    expect(await screen.findByText("This page updates by itself")).toBeVisible();

    refusal = { status: 503, body: { detail: "Down." } };
    await act(() => vi.advanceTimersByTimeAsync(IMPORT_POLL_MS));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("This page could not update");
    expect(alert).toHaveTextContent("The server cannot answer right now.");
    expect(alert).toHaveTextContent("Engage asks again every 15 seconds.");
    expect(screen.queryByText("This page updates by itself")).toBeNull();
    const failed = polls();
    await act(() => vi.advanceTimersByTimeAsync(IMPORT_POLL_MS * 4));
    expect(polls()).toBe(failed);

    refusal = null;
    batch = makeBatch(APPLIED);
    await act(() => vi.advanceTimersByTimeAsync(IMPORT_POLL_MS));
    expect(await screen.findByText("2 created, 1 error")).toBeVisible();
    expect(screen.queryByText("This page could not update")).toBeNull();
  });

  it("asks again when staff come back to the window", async () => {
    open({});
    expect(await screen.findByText(/2 to create/)).toBeVisible();

    batch = makeBatch({
      validated_at: "2026-10-05T14:00:00Z",
      counts: { ...batch.counts, create: 500 },
    });
    fireEvent.focus(window);

    expect(await screen.findByText(/500 to create/)).toBeVisible();
  });

  it("shows the errors first, by the column names of the file, and applies after a question", async () => {
    open({});

    expect(await screen.findByText(/2 to create, 1 error\. Nothing is imported/)).toBeVisible();
    expect(await screen.findByText("Row 4")).toBeVisible();
    expect(screen.getByText("Club name:")).toBeVisible();
    expect(requests.at(-1)?.path).toBe("batch-1/rows/?page=1&action=error");
    await userEvent.selectOptions(screen.getByLabelText("Show"), "create");
    await waitFor(() => expect(requests.at(-1)?.path).toBe("batch-1/rows/?page=1&action=create"));

    await userEvent.click(screen.getByRole("button", { name: "Apply import" }));
    const dialog = screen.getByRole("dialog", { name: "Import clubs?" });
    expect(dialog).toHaveTextContent("This creates 2 clubs.");
    expect(dialog).toHaveTextContent("An import cannot be undone.");
    expect(writes()).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Apply import" }));

    expect(await screen.findByText("Importing")).toBeVisible();
    expect(writes()).toEqual(["POST batch-1/apply/"]);
    expect(requests.find(({ method }) => method === "POST")?.body).toEqual({
      validated_at: batch.validated_at,
    });
    expect(screen.queryByRole("button", { name: "Cancel import" })).toBeNull();
  });

  it("opens on the remarks when there are no errors, and says so before it applies", async () => {
    open({ counts: { create: 500, error: 0, written: 0, remarks: 12 } });

    const review = await screen.findByRole("region", { name: "Review the rows" });
    expect(review).toHaveTextContent("12 rows have a remark to read.");
    expect(screen.getByLabelText("Show")).toHaveValue("remarks");
    expect(screen.getByRole("option", { name: "With remarks (12)" })).toBeInTheDocument();
    await waitFor(() => expect(requests.at(-1)?.path).toBe("batch-1/rows/?page=1&remarks=true"));
    expect(screen.getByRole("button", { name: "Download remarks" })).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Apply import" }));
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "12 rows have a remark. Read them before you apply.",
    );
  });

  it("leads from the errors to the remarks and back", async () => {
    open({ counts: { create: 500, error: 3, written: 0, remarks: 1 } });

    expect(await screen.findByLabelText("Show")).toHaveValue("error");
    expect(screen.getByRole("button", { name: "Download errors and remarks" })).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Show 1 row with a remark" }));
    expect(screen.getByLabelText("Show")).toHaveValue("remarks");
    expect(screen.getByLabelText("Show")).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: "Show 3 rows with an error" }));
    expect(screen.getByLabelText("Show")).toHaveValue("error");
  });

  it("offers no download when there is nothing in it", async () => {
    open({ counts: { create: 2, error: 0, written: 0, remarks: 0 } });

    expect(await screen.findByLabelText("Show")).toHaveValue("");
    expect(screen.queryByRole("button", { name: /Download/ })).toBeNull();
    expect(screen.queryByText(/remark to read/)).toBeNull();
  });

  it("shows in an opened row what each value became and what an update changes", async () => {
    rows = [
      {
        row_number: 2,
        action: "update",
        values: { source_id: "club-101", name: "Chess Circle", category: "academic" },
        errors: [],
        changed: ["name"],
        matches: { club: "Chess Club" },
        applied_at: null,
      },
    ];
    open({ counts: { update: 1, written: 0 } });

    expect(await screen.findByText("Now in Engage: Chess Club")).toBeVisible();
    await userEvent.click(screen.getByText("Row 2"));
    const terms = within(screen.getByRole("list", { name: "Rows of the file" })).getAllByRole(
      "term",
    );
    expect(terms.map((term) => term.textContent)).toEqual([
      "ID in the other system (column: Club ID)",
      "Name (column: Club name) Changes",
      "Category (category)",
    ]);
  });

  it("does not say that it failed when only the answer was lost", async () => {
    open({});
    await userEvent.click(await screen.findByRole("button", { name: "Apply import" }));
    isAnswerLost = true;
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Apply import" }),
    );

    expect(await screen.findByText("Importing")).toBeVisible();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.queryByText("That did not work")).toBeNull();
    expect(screen.queryByText("This import changed in the meantime")).toBeNull();
  });

  it("names the system, the file and the sign-in before it creates accounts", async () => {
    open({ kind: "people", sign_in_name: "Campus login", original_filename: "people.csv" });

    await userEvent.click(await screen.findByRole("button", { name: "Apply import" }));

    const terms = within(screen.getByRole("dialog", { name: "Import people?" })).getAllByRole(
      "term",
    );
    expect(terms.map((term) => [term.textContent, term.nextElementSibling?.textContent])).toEqual([
      ["System", "CampusGroups"],
      ["File", "people.csv"],
      ["Sign-in", "Campus login"],
    ]);
  });

  it("fails at once without a connection, and applies nothing when it is back", async () => {
    open({});
    await userEvent.click(await screen.findByRole("button", { name: "Apply import" }));
    onlineManager.setOnline(false);
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Apply import" }));

    expect(await screen.findByText("Check your connection, then try again.")).toBeVisible();
    await act(async () => onlineManager.setOnline(true));
    await waitFor(() => expect(polls()).toBeGreaterThan(1));
    expect(writes()).toEqual([]);
    expect(screen.getByText("Ready to import")).toBeVisible();
  });

  it("never says that nothing is imported once rows are written", async () => {
    open({ counts: { create: 4, written: 2 } });

    const review = await screen.findByRole("region", { name: "Review the rows" });
    expect(review).toHaveTextContent("4 to create. 2 rows were imported, and they stay.");
    expect(review).not.toHaveTextContent("Nothing");
    // The server keeps the columns from then on.
    expect(screen.queryByRole("button", { name: "Change the columns" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Cancel import" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("2 rows were imported, and they stay.");
    expect(dialog).not.toHaveTextContent("Nothing");
  });

  it("calls out errors in the result, also in the status", async () => {
    const counts = { create: 0, unchanged: 0, error: 20000, written: 0 };
    open({ status: "applied", counts });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Nothing was imported: 20,000 errors",
    );
    expect(screen.getByText("Nothing imported")).toBeVisible();
    expect(screen.queryByText("Imported")).toBeNull();
  });

  it("shows the skipped rows and their reasons after an import", async () => {
    open({ status: "applied", counts: { create: 0, update: 118, skip: 2, written: 118 } });

    expect(await screen.findByText("118 updated, 2 skipped")).toBeVisible();
    expect(screen.getByText(/^2 rows are skipped, because Engage keeps/)).toBeVisible();
    expect(screen.getByLabelText("Show")).toHaveValue("skip");
    expect(screen.getByRole("button", { name: "Download remarks" })).toBeVisible();
    // It would say 0, although every skipped row has a remark.
    expect(screen.queryByRole("option", { name: /With remarks/ })).toBeNull();
  });

  it("opens on the people who have an account, so that staff compare the names", async () => {
    open({ kind: "people", counts: { create: 40, unchanged: 3 } });

    expect(await screen.findByLabelText("Show")).toHaveValue("unchanged");
    const review = screen.getByRole("region", { name: "Review the rows" });
    expect(review).toHaveTextContent("3 people have an account already. Compare the names");
  });

  it("sends staff from the people to the memberships", async () => {
    open({ kind: "people", status: "applied", counts: { create: 3, written: 3 } });

    expect(await screen.findByText("3 created")).toBeVisible();
    expect(screen.getByText(/^Next, import the memberships/)).toBeVisible();
  });

  it.each([
    ["uploaded", null],
    ["validated", "2026-10-05T10:30:00Z"],
    ["failed", null],
  ] as const)("says how long the file of an import that waits is kept (%s)", async (status, at) => {
    open({ status, validated_at: at });

    expect(
      await screen.findByText(
        "Engage keeps the file for at most 7 days after the upload. Finish this import before that.",
      ),
    ).toBeVisible();
  });

  it("says how far a running import is", async () => {
    open({ status: "applying", counts: { create: 20000, written: 7300 } });

    expect(await screen.findByText(/7,300 rows written so far\./)).toBeVisible();
  });

  it("offers no import when every row has an error", async () => {
    open({ counts: { create: 0, error: 3 } });

    expect(await screen.findByText(/there is nothing to import/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Apply import" })).toBeNull();
    expect(screen.getByRole("link", { name: "Upload a corrected file" })).toBeVisible();
  });

  it("goes back from the columns to the review", async () => {
    open({});

    await userEvent.click(await screen.findByRole("button", { name: "Change the columns" }));
    expect(await screen.findByLabelText("Club ID")).toHaveValue("source_id");
    expect(screen.getByRole("heading", { name: "Choose the columns" })).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: "Back to the review" }));

    expect(screen.getByRole("heading", { name: "Review the rows" })).toHaveFocus();
    expect(writes()).toEqual([]);
  });

  it("says that the rows were deleted when an old import is opened", async () => {
    open({ ...APPLIED, headers: [], mapping: {} });

    expect(await screen.findByText("2 created, 1 error")).toBeVisible();
    expect(screen.getByText(/The rows of this import were deleted/)).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Rows" })).toBeNull();
  });
});

describe("a colleague who was faster", () => {
  /** What a colleague's check with other columns leads to. */
  const CHECKED_AGAIN = {
    validated_at: "2026-10-05T14:00:00Z",
    counts: { create: 500, error: 0, written: 0, remarks: 0 },
  };
  const REFUSED = {
    status: 400,
    body: { validated_at: ["This import was checked again. Review it first."] },
  };

  it("shows the new numbers and the reason when another check was made since", async () => {
    open({});
    await userEvent.click(await screen.findByRole("button", { name: "Apply import" }));
    batch = { ...batch, ...CHECKED_AGAIN };
    refusal = REFUSED;
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Apply import" }));

    expect(await screen.findByText(REFUSED.body.validated_at[0] ?? "")).toBeVisible();
    expect(await screen.findByText(/^500 to create/)).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText("This import changed in the meantime")).toBeNull();
    expect(requests.find(({ method }) => method === "POST")?.body).toEqual({
      validated_at: "2026-10-05T10:30:00Z",
    });
  });

  it("closes the question when the numbers change under it", async () => {
    open({});
    await userEvent.click(await screen.findByRole("button", { name: "Apply import" }));
    batch = { ...batch, ...CHECKED_AGAIN };
    fireEvent.focus(window);

    expect(await screen.findByText(/^500 to create/)).toBeVisible();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByText("This import changed in the meantime")).toBeVisible();
    expect(screen.getByText(/^The rows were checked again/)).toBeVisible();
  });

  it.each([
    {
      status: "applying" as const,
      body: ["This import has already started."],
      stage: "Importing",
      reason: "This import has already started.",
    },
    {
      status: "cancelled" as const,
      body: REFUSED.body,
      stage: "Cancelled",
      reason: "Somebody else was faster. This is where the import stands now.",
    },
  ])("does not ask for a review when the import is $status already", async (now) => {
    open({});
    await userEvent.click(await screen.findByRole("button", { name: "Apply import" }));
    batch = { ...batch, status: now.status };
    refusal = { status: 400, body: now.body };
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Apply import" }));

    expect(await screen.findByText(now.stage)).toBeVisible();
    expect(await screen.findByText(now.reason)).toBeVisible();
    expect(screen.queryByText(/Review it first/)).toBeNull();
  });

  it("says why a step was refused, until the import goes on", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    open({});
    await user.click(await screen.findByRole("button", { name: "Cancel import" }));
    batch = { ...batch, status: "applying" };
    refusal = {
      status: 400,
      body: ["This import has already started, so it cannot be cancelled."],
    };
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel import" }),
    );

    expect(await screen.findByText("Importing")).toBeVisible();
    expect(await screen.findByText(/^This import has already started/)).toBeVisible();

    batch = { ...batch, ...APPLIED };
    await act(() => vi.advanceTimersByTimeAsync(IMPORT_POLL_MS));
    expect(await screen.findByText("2 created, 1 error")).toBeVisible();
    expect(screen.queryByText(/^This import has already started/)).toBeNull();
  });

  it("says why the columns were refused, also when their form is gone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    open({ status: "uploaded", validated_at: null, counts: {} });
    const check = await screen.findByRole("button", { name: "Check the rows" });
    batch = { ...batch, status: "validating" };
    refusal = { status: 400, body: ["The columns of this import cannot be changed now."] };
    await user.click(check);

    expect(await screen.findByText("Checking the rows")).toBeVisible();
    const reason = "The columns of this import cannot be changed now.";
    expect(await screen.findByText(reason)).toBeVisible();

    // The check takes a moment, and the numbers after it are not about the columns chosen here.
    batch = makeBatch();
    await act(() => vi.advanceTimersByTimeAsync(IMPORT_POLL_MS));
    expect(await screen.findByRole("heading", { name: "Review the rows" })).toBeVisible();
    expect(screen.getByText(reason)).toBeVisible();
  });

  it("says why the form of the columns went away by itself", async () => {
    open({ status: "uploaded", validated_at: null, counts: {} });
    expect(await screen.findByLabelText("Club ID")).toBeVisible();

    batch = makeBatch({ status: "applying" });
    fireEvent.focus(window);

    expect(await screen.findByText("Importing")).toBeVisible();
    expect(screen.getByText("This import changed in the meantime")).toBeVisible();
    expect(screen.getByText("The columns you chose here were not saved.")).toBeVisible();
  });

  it("says so when a colleague goes back to the columns that were sent before", async () => {
    open({ status: "uploaded", validated_at: null, counts: {} });
    await userEvent.click(await screen.findByRole("button", { name: "Check the rows" }));
    expect(await screen.findByText("Checking the rows")).toBeVisible();
    batch = makeBatch({ mapping: { ...batch.mapping } });
    fireEvent.focus(window);
    await userEvent.click(await screen.findByRole("button", { name: "Change the columns" }));

    batch = { ...batch, status: "validating", validated_at: null };
    fireEvent.focus(window);

    expect(await screen.findByText("The columns you chose here were not saved.")).toBeVisible();
  });

  it("does not say so when the columns were saved and only the answers were lost", async () => {
    open({ status: "uploaded", validated_at: null, counts: {} });
    const check = await screen.findByRole("button", { name: "Check the rows" });
    const saved = makeBatch({ status: "validating", validated_at: null });
    refusal = { status: 502, body: {} };
    await userEvent.click(check);
    expect(await screen.findAllByText(/The server cannot answer right now/)).not.toEqual([]);

    batch = saved;
    refusal = null;
    fireEvent.focus(window);

    expect(await screen.findByText("Checking the rows")).toBeVisible();
    expect(screen.queryByText("This import changed in the meantime")).toBeNull();
  });

  it("does not say so after the staff member's own step", async () => {
    open({ status: "uploaded", validated_at: null, counts: {} });
    await userEvent.click(await screen.findByRole("button", { name: "Check the rows" }));

    expect(await screen.findByText("Checking the rows")).toBeVisible();
    expect(screen.queryByText("This import changed in the meantime")).toBeNull();
  });
});

describe("a failed import", () => {
  it("reads a file again, and offers only a new upload once the file is gone", async () => {
    open({
      status: "failed",
      headers: [],
      mapping: {},
      counts: {},
      validated_at: null,
      error_message: "The file could not be read because of a technical problem. Try again.",
    });
    expect(await screen.findByText(/because of a technical problem/)).toBeVisible();

    refusal = {
      status: 400,
      body: ["The data of this import was deleted. Upload the file again."],
    };
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/The data of this import was deleted/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getByRole("link", { name: "Upload a corrected file" })).toBeVisible();
    expect(writes()).toEqual(["POST batch-1/reread/"]);
  });

  it("keeps the columns when the check failed, so the rows can be checked again", async () => {
    open({
      status: "failed",
      validated_at: null,
      counts: {},
      error_message: "The rows could not be checked because of a technical problem. Try again.",
    });

    expect(await screen.findByText("The rows were not checked")).toBeVisible();
    expect(await screen.findByLabelText("Club ID")).toHaveValue("source_id");
    await userEvent.click(screen.getByRole("button", { name: "Check the rows" }));
    expect(await screen.findByText("Checking the rows")).toBeVisible();
  });

  it("goes on where the import stopped, without another question", async () => {
    rows = [
      {
        row_number: 2,
        action: "create",
        values: { name: "Chess" },
        errors: [],
        changed: [],
        matches: {},
        applied_at: "x",
      },
      {
        row_number: 3,
        action: "create",
        values: { name: "Film" },
        errors: [],
        changed: [],
        matches: {},
        applied_at: null,
      },
    ];
    open({ status: "failed", counts: { create: 2 }, error_message: "The import stopped." });

    const list = await screen.findByRole("list", { name: "Rows of the file" });
    const [first, second] = within(list).getAllByRole("listitem");
    expect(first).toHaveTextContent("Created");
    expect(second).toHaveTextContent("Not imported");
    await userEvent.click(screen.getByRole("button", { name: "Import the rest" }));
    expect(await screen.findByText("Importing")).toBeVisible();
    expect(writes()).toEqual(["POST batch-1/apply/"]);
  });

  it("opens a stopped import on the rows that are not imported", async () => {
    open({ status: "failed", counts: { create: 20000, error: 1, written: 7300, remarks: 4 } });

    expect(await screen.findByLabelText("Show")).toHaveValue("waiting");
    expect(screen.getByRole("option", { name: "Not imported" })).toBeInTheDocument();
    await waitFor(() => expect(requests.at(-1)?.path).toBe("batch-1/rows/?page=1&waiting=true"));
  });

  it("says before and after cancelling that the imported rows stay", async () => {
    open({
      status: "failed",
      counts: { create: 4, written: 2 },
      error_message: "Not enough memory.",
    });

    await userEvent.click(await screen.findByRole("button", { name: "Cancel import" }));
    const dialog = screen.getByRole("dialog", { name: "Cancel this import?" });
    expect(dialog).toHaveTextContent("2 rows were imported, and they stay.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel import" }));

    expect(await screen.findByText("This import was cancelled after it had started")).toBeVisible();
    expect(screen.getByText(/^2 rows were imported, and they stay/)).toBeVisible();
  });

  it("says that Engage cancelled an import which nobody finished", async () => {
    const reason = "Nobody finished this import in time, so Engage cancelled it.";
    open({ status: "cancelled", counts: { create: 4, written: 0 }, error_message: reason });

    expect(await screen.findByText("Nothing was imported from this file")).toBeVisible();
    expect(screen.getByText(`${reason} The uploaded file was deleted.`)).toBeVisible();
  });

  it("cannot go on once its rows were deleted", async () => {
    open({ status: "failed", headers: [], mapping: {}, error_message: "The import stopped." });

    expect(await screen.findByText("The import stopped, and it cannot go on")).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByRole("link", { name: "Upload the file again" })).toBeVisible();
  });
});
