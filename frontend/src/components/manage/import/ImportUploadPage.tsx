/**
 * Staff form at /manage/import/new: what a file holds, which sign-in its people use, which system
 * it comes from, and the file. The columns are chosen on the next page, once the file was read.
 */

import type React from "react";
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useCreateImport, useImportChoices } from "../../../hooks/useImports";
import { ApiError, apiFormErrors, failureAdvice, fetchImportCsv } from "../../../lib/api";
import {
  FILE_TOO_LARGE,
  KIND_INFO,
  MAX_IMPORT_BYTES,
  SOURCE_KEY_MAX,
  timeZoneAdvice,
} from "../../../lib/imports";
import { slugify } from "../../../lib/utils";
import type { ImportChoices, ImportKind } from "../../../types";
import { Alert } from "../../common/Alert";
import { Button, buttonClasses } from "../../common/Button";
import { controlClassName, FormField } from "../../common/FormField";
import { FormErrorSummary, FormFooter, FormSection } from "../../common/FormParts";
import { Input } from "../../common/Input";
import { Skeleton } from "../../common/Skeleton";
import { CsvDownloadButton } from "../../reports/ReportParts";
import { Breadcrumbs } from "../../shell/Breadcrumbs";

/** The parts of the form that can be wrong, in the order of the form. */
const FIELDS = {
  kind: "What the file holds",
  sign_in: "Sign-in",
  source: "System",
  source_label: "Name of the system",
  source_key: "Short name",
  file: "File",
} as const;
type Field = keyof typeof FIELDS;
type Messages = Partial<Record<Field, string>>;

/** Which field of the form a name in the server's answer belongs to. */
const SERVER_FIELDS: Record<string, Field> = {
  kind: "kind",
  login_provider_id: "sign_in",
  lti_registration_id: "sign_in",
  source_label: "source_label",
  source_key: "source_key",
  file: "file",
};

/** The choice of a system that nothing was imported from before. */
const NEW_SOURCE = "+new";
/** Letters, digits, hyphens and underscores, as the server takes them. */
const SOURCE_KEY = /^[-\w]+$/;

const fieldId = (field: Field) => `import-${field.replace("_", "-")}`;

/** Moves to the first field that has a message. */
function focusFirst(messages: Messages): void {
  const first = (Object.keys(FIELDS) as Field[]).find((field) => messages[field]);
  if (first) document.getElementById(fieldId(first))?.focus();
}

/**
 * Splits a refused upload into messages for the fields and one for the form.
 *
 * @param error - What the upload threw, or null.
 * @returns The messages.
 */
function serverMessages(error: Error | null): { fields: Messages; formError: string | null } {
  if (error instanceof ApiError && error.status === 413) {
    return { fields: { file: FILE_TOO_LARGE }, formError: null };
  }
  if (error && !(error instanceof ApiError)) {
    // A browser refuses to send a file that was saved again after it was chosen. When only the
    // answer was lost, a second try would make a second import.
    return {
      fields: {},
      formError:
        "The file could not be sent, or the answer was lost. Check your connection. If the list of imports does not have the file, choose it again.",
    };
  }
  if (error && !error.fields) return { fields: {}, formError: failureAdvice(error) };
  const known = apiFormErrors(error, Object.keys(SERVER_FIELDS));
  const fields: Messages = {};
  for (const [name, message] of Object.entries(known.fields)) {
    const field = SERVER_FIELDS[name];
    if (field) fields[field] = message;
  }
  return { fields, formError: known.formError };
}

/**
 * The upload page.
 *
 * @returns The form, a skeleton while the choices load, or advice for when they cannot load.
 */
export const ImportUploadPage: React.FC = () => {
  const choices = useImportChoices();

  return (
    <div className="mx-auto w-full max-w-[640px] space-y-6">
      <div>
        <Breadcrumbs
          items={[{ label: "Import data", to: "/manage/import" }, { label: "Upload a file" }]}
        />
        <h1 className="text-title text-text">Upload a file</h1>
        <p className="text-body text-muted">
          Nothing is imported yet. You choose the columns and review every row first.
        </p>
      </div>
      {choices.isPending && (
        <div role="status" aria-busy="true">
          <span className="sr-only">Loading the form</span>
          <Skeleton className="h-96 w-full" />
        </div>
      )}
      {choices.isError && !choices.data && (
        <Alert
          variant="danger"
          title="The form could not load"
          action={
            <Button variant="outline" size="sm" onClick={() => choices.refetch()}>
              Try again
            </Button>
          }
        >
          {failureAdvice(choices.error)}
        </Alert>
      )}
      {choices.data && <UploadForm choices={choices.data} />}
    </div>
  );
};

/**
 * The form. It starts once the choices are there, so the only sign-in can be chosen already.
 *
 * @param props - What the server offers.
 * @returns The form.
 */
const UploadForm: React.FC<{ choices: ImportChoices }> = ({ choices }) => {
  const navigate = useNavigate();
  const create = useCreateImport();
  const { sources } = choices;
  const signInGroups = [
    { label: "Login providers", field: "login_provider_id", items: choices.login_providers },
    { label: "LTI platforms", field: "lti_registration_id", items: choices.lti_registrations },
  ].map(({ label: groupLabel, field, items }) => ({
    label: groupLabel,
    options: items.map(({ id, name }) => ({ value: `${field}:${id}`, name })),
  }));
  const signIns = signInGroups.flatMap((group) => group.options);
  const [kind, setKind] = useState<ImportKind | null>(null);
  const [signIn, setSignIn] = useState(() =>
    signIns.length === 1 ? (signIns[0]?.value ?? "") : "",
  );
  // Never chosen for staff, not even when there is only one: IDs of another system would then
  // change the wrong records.
  const [source, setSource] = useState(sources.length === 0 ? NEW_SOURCE : "");
  const [label, setLabel] = useState("");
  const [typedKey, setTypedKey] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [checked, setChecked] = useState<Messages>({});

  useEffect(() => {
    // Not in the mutation's own callback: the fields are still disabled there.
    if (create.error) focusFirst(serverMessages(create.error).fields);
  }, [create.error]);

  const isNewSource = source === NEW_SOURCE;
  // The short name follows the name until somebody types their own.
  const sourceKey = typedKey ?? slugify(label).slice(0, SOURCE_KEY_MAX).replace(/-+$/, "");
  // A sign-in can be switched off while the form is open. Another one is never chosen for staff,
  // because the sign-in decides who gets the accounts.
  const chosenSignIn = signIns.some((item) => item.value === signIn) ? signIn : "";
  const columns = choices.kinds.find((option) => option.kind === kind)?.columns ?? [];
  const timeAdvice = kind && timeZoneAdvice(kind, choices.campus_time_zone);

  const refused = serverMessages(create.error);
  const messages: Messages = { ...refused.fields, ...checked };
  const summary = (Object.keys(FIELDS) as Field[]).flatMap((field) => {
    const message = messages[field];
    return message ? [{ id: fieldId(field), label: FIELDS[field], message }] : [];
  });

  /** Forgets the messages about a field that somebody just changed, and old refusals. */
  const touch = (...fields: Field[]) => {
    create.reset();
    // The server's other messages would go with the reset, so they are kept here.
    setChecked((before) => {
      const next: Messages = { ...refused.fields, ...before };
      for (const field of fields) delete next[field];
      return next;
    });
  };

  /** Checks what the server would refuse, so that nobody waits for an upload to learn it. */
  const problems = (): Messages => {
    const found: Messages = {};
    if (!kind) found.kind = "Choose what the file holds.";
    if (kind === "people" && !chosenSignIn) found.sign_in = "Choose the sign-in of these people.";
    if (!source) found.source = "Choose the system the file comes from.";
    if (isNewSource) {
      const taken = sources.find((item) => item.source_key === sourceKey);
      const name = label.trim().toLowerCase();
      // The pages of an import show only the name, so two systems with one name look the same.
      const isNameTaken = sources.some((item) => item.source_label.toLowerCase() === name);
      if (!name) found.source_label = "Enter the name of the system.";
      if (isNameTaken) {
        found.source_label =
          "There is a system with this name. Choose it above, or enter another name.";
      } else if (!SOURCE_KEY.test(sourceKey)) {
        found.source_key = "Enter a short name with letters, numbers and hyphens.";
      } else if (taken) {
        found.source_key = `${taken.source_label} has this short name. Choose that system above, or enter another short name.`;
      }
    }
    if (!file) found.file = "Choose a CSV or XLSX file.";
    else if (file.size > MAX_IMPORT_BYTES) found.file = FILE_TOO_LARGE;
    else if (file.size === 0) found.file = "This file is empty. Choose another one.";
    return found;
  };

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    create.reset();
    const found = problems();
    setChecked(found);
    if (!kind || !file || Object.keys(found).length > 0) {
      focusFirst(found);
      return;
    }
    const form = new FormData();
    const known = sources.find((item) => item.source_key === source);
    form.set("kind", kind);
    form.set("source_key", known?.source_key ?? sourceKey);
    form.set("source_label", known?.source_label ?? label.trim());
    if (kind === "people") {
      const [name = "", id = ""] = chosenSignIn.split(":");
      form.set(name, id);
    }
    form.set("file", file);
    create.mutate(form, {
      // The form is replaced, so going back does not lead to a file that was sent already.
      onSuccess: (batch) => navigate(`/manage/import/${batch.id}`, { replace: true }),
    });
  };

  return (
    <form onSubmit={handleSubmit} noValidate className="space-y-8">
      <FormErrorSummary errors={summary} formError={refused.formError ?? undefined} />

      {/* A change during the upload would drop its answer, and the file could be sent twice. */}
      <fieldset disabled={create.isPending} className="min-w-0 space-y-8">
        <fieldset
          className="min-w-0 space-y-3"
          aria-describedby={`${fieldId("kind")}-hint${messages.kind ? ` ${fieldId("kind")}-error` : ""}`}
        >
          <legend className="w-full border-b border-border pb-2 text-subheading text-text">
            What the file holds
          </legend>
          <p id={`${fieldId("kind")}-hint`} className="text-small text-muted">
            Import the files in this order. Leave out what you do not have.
          </p>
          <div className="space-y-2">
            {choices.kinds.map((option, index) => (
              <label
                key={option.kind}
                className="flex min-h-11 cursor-pointer items-start gap-3 rounded-control border border-border bg-surface px-3 py-2.5 hover:bg-surface-subtle has-checked:border-primary has-checked:bg-surface-tint"
              >
                <input
                  id={index === 0 ? fieldId("kind") : undefined}
                  type="radio"
                  name="kind"
                  value={option.kind}
                  checked={kind === option.kind}
                  onChange={() => {
                    setKind(option.kind);
                    touch("kind", "sign_in");
                  }}
                  className="mt-1 size-4 shrink-0 accent-primary"
                />
                <span className="min-w-0">
                  <span className="block text-body font-semibold text-text">
                    {index + 1}. {KIND_INFO[option.kind].label}
                  </span>
                  <span className="block text-small text-muted">
                    {KIND_INFO[option.kind].about}
                  </span>
                </span>
              </label>
            ))}
          </div>
          {messages.kind && (
            <p id={`${fieldId("kind")}-error`} className="text-small font-medium text-danger-text">
              {messages.kind}
            </p>
          )}
          {kind && (
            <div className="space-y-3 pt-1">
              <p className="break-words text-small text-text">
                Needed columns:{" "}
                {columns
                  .filter((column) => column.required)
                  .map((column) => column.name)
                  .join(", ")}
                . Your columns can have other names.
              </p>
              {timeAdvice && <p className="break-words text-small text-text">{timeAdvice}</p>}
              <CsvDownloadButton
                label="Download the template"
                onDownload={() => fetchImportCsv(`templates/${kind}.csv`)}
              />
            </div>
          )}
        </fieldset>

        {kind === "people" && (
          <FormSection legend="Which sign-in do these people use?">
            {signIns.length > 0 ? (
              <FormField
                id={fieldId("sign_in")}
                label={FIELDS.sign_in}
                hint="Whoever signs in with a sign-in ID from the file gets the account. An email address or a username is not a sign-in ID."
                error={messages.sign_in}
              >
                {(a11y) => (
                  <select
                    {...a11y}
                    value={chosenSignIn}
                    onChange={(event) => {
                      setSignIn(event.target.value);
                      touch("sign_in");
                    }}
                    className={controlClassName}
                  >
                    <option value="" disabled>
                      Choose a sign-in
                    </option>
                    {signInGroups.map(
                      (group) =>
                        group.options.length > 0 && (
                          <optgroup key={group.label} label={group.label}>
                            {group.options.map((item) => (
                              <option key={item.value} value={item.value}>
                                {item.name}
                              </option>
                            ))}
                          </optgroup>
                        ),
                    )}
                  </select>
                )}
              </FormField>
            ) : (
              <Alert variant="warning" title="No sign-in is set up">
                Add a login provider or an LTI platform first. Then come back to import people.
              </Alert>
            )}
            <p className="text-small text-text">
              <strong>Tell these people first.</strong> They get an account before they know about
              Engage.
            </p>
          </FormSection>
        )}

        <FormSection legend="Where the file comes from">
          {sources.length > 0 && (
            <FormField
              id={fieldId("source")}
              label={FIELDS.source}
              hint="Choose the same one for all files from one system. It ties their IDs together."
              error={messages.source}
            >
              {(a11y) => (
                <select
                  {...a11y}
                  value={source}
                  onChange={(event) => {
                    setSource(event.target.value);
                    touch("source", "source_label", "source_key");
                  }}
                  className={controlClassName}
                >
                  <option value="" disabled>
                    Choose a system
                  </option>
                  {sources.map((item) => (
                    <option key={item.source_key} value={item.source_key}>
                      {item.source_label} ({item.source_key})
                    </option>
                  ))}
                  <option value={NEW_SOURCE}>Another system</option>
                </select>
              )}
            </FormField>
          )}
          {isNewSource && (
            <>
              <FormField
                id={fieldId("source_label")}
                label={FIELDS.source_label}
                hint={`People see it on their record: "Imported from ${label.trim() || "CampusGroups"}".`}
                error={messages.source_label}
              >
                {(a11y) => (
                  <Input
                    {...a11y}
                    value={label}
                    maxLength={200}
                    autoComplete="off"
                    onChange={(event) => {
                      setLabel(event.target.value);
                      touch("source_label", "source_key");
                    }}
                  />
                )}
              </FormField>
              <FormField
                id={fieldId("source_key")}
                label={FIELDS.source_key}
                hint="It ties all files from this system together. You can choose it again for the next file."
                error={messages.source_key}
              >
                {(a11y) => (
                  <Input
                    {...a11y}
                    value={sourceKey}
                    maxLength={SOURCE_KEY_MAX}
                    autoComplete="off"
                    autoCapitalize="none"
                    spellCheck={false}
                    onChange={(event) => {
                      // "CampusGroups" and "campusgroups" would be two systems.
                      setTypedKey(event.target.value.toLowerCase());
                      touch("source_key");
                    }}
                  />
                )}
              </FormField>
            </>
          )}
        </FormSection>

        <FormSection legend="The file">
          <FormField
            id={fieldId("file")}
            label={FIELDS.file}
            hint="CSV in UTF-8 or XLSX, at most 5 MB. The first row has the column names."
            error={messages.file}
          >
            {(a11y) => (
              <input
                {...a11y}
                type="file"
                accept=".csv,.xlsx"
                onChange={(event) => {
                  setFile(event.target.files?.[0] ?? null);
                  touch("file");
                }}
                className="block min-h-11 w-full text-body text-text file:mr-3 file:min-h-11 file:cursor-pointer file:rounded-control file:border file:border-solid file:border-control file:bg-surface file:px-3 file:text-body file:font-semibold file:text-text"
              />
            )}
          </FormField>
          {kind !== "clubs" && kind !== "events" && (
            <p className="text-small text-text">
              <strong>Take out people who asked to be erased.</strong> A file could bring them back.
            </p>
          )}
        </FormSection>
      </fieldset>

      <FormFooter>
        {create.isPending ? (
          <Button variant="outline" disabled>
            Cancel
          </Button>
        ) : (
          <Link to="/manage/import" className={buttonClasses("outline")}>
            Cancel
          </Link>
        )}
        <Button type="submit" isLoading={create.isPending}>
          Upload file
        </Button>
      </FormFooter>
    </form>
  );
};
