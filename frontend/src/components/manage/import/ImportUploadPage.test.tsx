import { onlineManager } from "@tanstack/react-query";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "../../../lib/api";
import { MAX_IMPORT_BYTES } from "../../../lib/imports";
import { IMPORT_CHOICES, makeBatch } from "../../../test/imports";
import { renderWithProviders } from "../../../test/render";
import type { ImportBatch, ImportChoices } from "../../../types";
import { ImportUploadPage } from "./ImportUploadPage";

const FILE = new File(["source_id,name\n1,Chess\n"], "clubs.csv", { type: "text/csv" });

function open(choices: Partial<ImportChoices> = {}): void {
  vi.spyOn(api.imports, "choices").mockResolvedValue({ ...IMPORT_CHOICES, ...choices });
  renderWithProviders(
    <Routes>
      <Route path="/manage/import/new" element={<ImportUploadPage />} />
      <Route path="/manage/import/:id" element={<p>The import</p>} />
    </Routes>,
    { route: "/manage/import/new" },
  );
}

/** Chooses the system that a file was imported from before. */
const chooseSystem = (key = "campusgroups") =>
  userEvent.selectOptions(screen.getByLabelText("System"), key);

const upload = () => userEvent.click(screen.getByRole("button", { name: "Upload file" }));

/** The form fields of the last upload. */
function sent(): Record<string, FormDataEntryValue> {
  const [form] = vi.mocked(api.imports.create).mock.lastCall ?? [];
  return Object.fromEntries(form?.entries() ?? []);
}

beforeEach(() => {
  vi.spyOn(api.imports, "create").mockResolvedValue(makeBatch({ status: "reading" }));
  // The form's footer measures itself, and jsdom has no layout to measure.
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  onlineManager.setOnline(true);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("ImportUploadPage", () => {
  it("asks for the system even when there is only one, and sends its short name as it is", async () => {
    open({ sources: [{ source_key: "Campus_Groups", source_label: "CampusGroups" }] });

    await userEvent.click(await screen.findByRole("radio", { name: /Clubs/ }));
    await userEvent.upload(screen.getByLabelText("File"), FILE);
    await upload();
    expect(screen.getByLabelText("System")).toHaveAccessibleDescription(
      /Choose the system the file comes from/,
    );
    expect(api.imports.create).not.toHaveBeenCalled();
    await chooseSystem("Campus_Groups");
    await upload();

    expect(await screen.findByText("The import")).toBeVisible();
    expect(sent()).toMatchObject({
      kind: "clubs",
      source_key: "Campus_Groups",
      source_label: "CampusGroups",
    });
    expect(sent()).not.toHaveProperty("login_provider_id");
  });

  it("names the time zone of times without an offset, for the files that have dates", async () => {
    const kinds = (["clubs", "memberships", "events", "attendance"] as const).map((kind) => ({
      kind,
      columns: [],
    }));
    open({ campus_time_zone: "Asia/Dubai", kinds });

    await userEvent.click(await screen.findByRole("radio", { name: /Clubs/ }));
    expect(screen.queryByText(/Asia\/Dubai/)).toBeNull();
    await userEvent.click(screen.getByRole("radio", { name: /Past events/ }));
    expect(screen.getByText(/without an offset.*campus time zone, Asia\/Dubai/)).toBeVisible();
    await userEvent.click(screen.getByRole("radio", { name: /Memberships/ }));
    expect(screen.getByText(/^Days are read in the campus time zone, Asia\/Dubai/)).toBeVisible();
    await userEvent.click(screen.getByRole("radio", { name: /Attendance/ }));
    expect(screen.getByText(/time zone of the event.*Asia\/Dubai/)).toBeVisible();
  });

  it("makes a short name for a new system, and refuses one that is in use", async () => {
    open();

    await userEvent.click(await screen.findByRole("radio", { name: /Clubs/ }));
    await userEvent.selectOptions(screen.getByLabelText("System"), "Another system");
    await userEvent.type(screen.getByLabelText("Name of the system"), "Campus Groups");
    expect(screen.getByLabelText("Short name")).toHaveValue("campus-groups");
    await userEvent.clear(screen.getByLabelText("Short name"));
    await userEvent.type(screen.getByLabelText("Short name"), "CampusGroups");
    await userEvent.upload(screen.getByLabelText("File"), FILE);
    await upload();

    const shortName = screen.getByLabelText("Short name");
    expect(shortName).toHaveFocus();
    expect(shortName).toHaveAccessibleDescription(/CampusGroups has this short name/);
    expect(api.imports.create).not.toHaveBeenCalled();
    await userEvent.type(shortName, "-2");
    await upload();
    expect(await screen.findByText("The import")).toBeVisible();
    expect(sent()).toMatchObject({ source_key: "campusgroups-2", source_label: "Campus Groups" });
  });

  it("refuses a second system with the name of another one", async () => {
    open();
    await userEvent.click(await screen.findByRole("radio", { name: /Clubs/ }));
    await userEvent.selectOptions(screen.getByLabelText("System"), "Another system");
    await userEvent.type(screen.getByLabelText("Name of the system"), "campusgroups ");
    await userEvent.clear(screen.getByLabelText("Short name"));
    await userEvent.type(screen.getByLabelText("Short name"), "cg");
    await userEvent.upload(screen.getByLabelText("File"), FILE);
    await upload();

    const name = screen.getByLabelText("Name of the system");
    expect(name).toHaveFocus();
    expect(name).toHaveAccessibleDescription(/There is a system with this name/);
    expect(api.imports.create).not.toHaveBeenCalled();
  });

  it("asks for a sign-in only for people, and puts a refusal of it next to it", async () => {
    vi.mocked(api.imports.create).mockRejectedValueOnce(
      new ApiError(400, undefined, {
        login_provider_id: ["This sign-in identifies people by email address."],
      }),
    );
    open();

    await userEvent.click(await screen.findByRole("radio", { name: /People/ }));
    await chooseSystem();
    await userEvent.upload(screen.getByLabelText("File"), FILE);
    await upload();
    expect(screen.getByLabelText("Sign-in")).toHaveAccessibleDescription(
      /Choose the sign-in of these people/,
    );
    expect(api.imports.create).not.toHaveBeenCalled();

    await userEvent.selectOptions(screen.getByLabelText("Sign-in"), "Campus login");
    await upload();
    expect(sent()).toMatchObject({ login_provider_id: "provider-1" });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Sign-in: This sign-in identifies people by email address.",
    );
    expect(screen.getByLabelText("Sign-in")).toBeInvalid();
    expect(screen.getByLabelText("Sign-in")).toHaveFocus();

    await userEvent.selectOptions(screen.getByLabelText("Sign-in"), "Campus LMS");
    expect(screen.queryByRole("alert")).toBeNull();
    await userEvent.click(screen.getByRole("radio", { name: /Clubs/ }));
    expect(screen.queryByLabelText("Sign-in")).toBeNull();
    await upload();
    expect(await screen.findByText("The import")).toBeVisible();
    expect(sent()).not.toHaveProperty("lti_registration_id");
  });

  it("chooses no other sign-in when the chosen one was switched off meanwhile", async () => {
    vi.mocked(api.imports.create).mockRejectedValueOnce(
      new ApiError(400, undefined, { login_provider_id: ["This sign-in is switched off."] }),
    );
    open();
    await userEvent.click(await screen.findByRole("radio", { name: /People/ }));
    await chooseSystem();
    await userEvent.selectOptions(screen.getByLabelText("Sign-in"), "Campus login");
    await userEvent.upload(screen.getByLabelText("File"), FILE);
    vi.mocked(api.imports.choices).mockResolvedValue({ ...IMPORT_CHOICES, login_providers: [] });
    await upload();

    expect(await screen.findByRole("alert")).toHaveTextContent("This sign-in is switched off.");
    await vi.waitFor(() => expect(screen.getByLabelText("Sign-in")).toHaveValue(""));
    await upload();
    expect(screen.getByLabelText("Sign-in")).toHaveAccessibleDescription(
      /Choose the sign-in of these people/,
    );
    expect(api.imports.create).toHaveBeenCalledTimes(1);
  });

  it("lists everything that is missing and moves to the first of it", async () => {
    open({ sources: [] });

    await screen.findByLabelText("Name of the system");
    await upload();

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Fix 4 fields to continue");
    expect(alert).toHaveTextContent("What the file holds: Choose what the file holds.");
    expect(alert).toHaveTextContent("File: Choose a CSV or XLSX file.");
    expect(screen.getByRole("radio", { name: /Clubs/ })).toHaveFocus();
  });

  it("says what to do about a large file, before and after the server sees it", async () => {
    const advice = "This file is over 5 MB. Split it into smaller files.";
    vi.mocked(api.imports.create).mockRejectedValueOnce(new ApiError(413));
    open();

    await userEvent.click(await screen.findByRole("radio", { name: /Clubs/ }));
    await chooseSystem();
    const large = new File(["x"], "large.csv");
    Object.defineProperty(large, "size", { value: MAX_IMPORT_BYTES + 1 });
    await userEvent.upload(screen.getByLabelText("File"), large);
    await upload();
    expect(screen.getByRole("alert")).toHaveTextContent(advice);
    expect(api.imports.create).not.toHaveBeenCalled();

    await userEvent.upload(screen.getByLabelText("File"), FILE);
    await upload();
    expect(await screen.findByRole("alert")).toHaveTextContent(advice);
  });

  it("cannot be changed or sent twice while the file uploads", async () => {
    let finish = (_batch: ImportBatch) => {};
    vi.mocked(api.imports.create).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    open();
    await userEvent.click(await screen.findByRole("radio", { name: /Clubs/ }));
    await chooseSystem();
    await userEvent.upload(screen.getByLabelText("File"), FILE);
    await upload();

    for (const control of [
      screen.getByRole("radio", { name: /People/ }),
      screen.getByLabelText("System"),
      screen.getByLabelText("File"),
      screen.getByRole("button", { name: "Upload file" }),
      screen.getByRole("button", { name: "Cancel" }),
    ]) {
      expect(control).toBeDisabled();
    }
    finish(makeBatch({ status: "reading" }));
    expect(await screen.findByText("The import")).toBeVisible();
    expect(api.imports.create).toHaveBeenCalledTimes(1);
  });

  it("says at once that the file was not sent when there is no connection", async () => {
    vi.mocked(api.imports.create).mockRejectedValueOnce(new TypeError("Failed to fetch"));
    open();
    await userEvent.click(await screen.findByRole("radio", { name: /Clubs/ }));
    await chooseSystem();
    await userEvent.upload(screen.getByLabelText("File"), FILE);
    onlineManager.setOnline(false);
    await upload();

    expect(await screen.findByRole("alert")).toHaveTextContent("The file could not be sent");
  });

  it("downloads the template without sending the form", async () => {
    vi.stubGlobal("fetch", async () => new Response("Down.", { status: 503 }));
    open();

    await userEvent.click(await screen.findByRole("radio", { name: /Clubs/ }));
    expect(screen.getByText(/Needed columns: source_id, name\./)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Download the template" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The server cannot answer right now. Try again in a few minutes.",
    );
    expect(screen.queryByText(/to continue/)).toBeNull();
  });

  it("says what to do when no sign-in is set up", async () => {
    open({ login_providers: [], lti_registrations: [] });

    await userEvent.click(await screen.findByRole("radio", { name: /People/ }));

    expect(screen.getByText("No sign-in is set up")).toBeVisible();
    expect(screen.queryByLabelText("Sign-in")).toBeNull();
  });
});
