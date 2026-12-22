/**
 * Which column of the file is which field: one select for each column, and a list of the fields
 * that Engage needs. The suggestion of the server is filled in.
 */

import { CircleAlert, CircleCheck } from "lucide-react";
import type React from "react";
import { useId, useState } from "react";
import { apiFormErrors } from "../../../lib/api";
import { columnOf, fieldLabel, missingFields, repeatedColumns } from "../../../lib/imports";
import { cn } from "../../../lib/utils";
import type { ImportBatch, ImportColumn } from "../../../types";
import { Button } from "../../common/Button";
import { controlClassName, FormField } from "../../common/FormField";
import { FormErrorSummary } from "../../common/FormParts";

/** Props for {@link ColumnMappingForm}. */
export interface ColumnMappingFormProps {
  batch: ImportBatch;
  /** The fields of this kind of file, in the order of the template. */
  columns: ImportColumn[];
  isSaving: boolean;
  /** Why the server refused the last try, if it did. */
  error: Error | null;
  onSubmit: (mapping: Record<string, string>) => void;
  /** The button beside "Check the rows": cancels the import, or goes back to the review. */
  secondaryAction: React.ReactNode;
}

/**
 * The form that sets the columns and starts the check of the rows.
 *
 * @param props - The import, its fields and the actions.
 * @returns The form.
 */
export const ColumnMappingForm: React.FC<ColumnMappingFormProps> = ({
  batch,
  columns,
  isSaving,
  error,
  onSubmit,
  secondaryAction,
}) => {
  const formId = useId();
  const { headers } = batch;
  const names = new Set(columns.map((column) => column.name));
  const [mapping, setMapping] = useState<Record<string, string>>(() =>
    // The columns of an earlier file can name a field that Engage no longer has.
    Object.fromEntries(
      headers.map((header) => {
        const field = batch.mapping[header] ?? "";
        return [header, names.has(field) ? field : ""];
      }),
    ),
  );
  const [wasChecked, setWasChecked] = useState(false);

  const missing = missingFields(columns, mapping);
  const repeated = repeatedColumns(headers, mapping);
  const selectId = (index: number) => `${formId}-column-${index}`;
  const neededId = (field: string) => `${formId}-needed-${field}`;
  const refused = apiFormErrors(error, []);
  const needed = columns.filter((column) => column.required);
  const optional = columns.filter((column) => !column.required);

  const problems = [
    ...missing.map((field) => ({
      id: neededId(field),
      label: fieldLabel(field),
      message: "Choose a column for it.",
    })),
    ...headers.flatMap((header, index) =>
      repeated.has(header)
        ? [{ id: selectId(index), label: header, message: repeatedText(repeated.get(header)) }]
        : [],
    ),
  ];

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setWasChecked(true);
    if (problems[0]) {
      document.getElementById(problems[0].id)?.focus();
      return;
    }
    onSubmit(mapping);
  };

  return (
    <form onSubmit={handleSubmit} noValidate className="space-y-6">
      <FormErrorSummary
        errors={wasChecked ? problems : []}
        formError={problems.length === 0 ? (refused.formError ?? undefined) : undefined}
      />

      <section aria-labelledby={`${formId}-needed`} className="space-y-1">
        <h3 id={`${formId}-needed`} className="text-subheading text-text">
          Needed fields
        </h3>
        <ul>
          {needed.map(({ name }) => {
            const column = columnOf(mapping, name);
            const isWrong = column === null && wasChecked;
            const Icon = column === null ? CircleAlert : CircleCheck;
            return (
              <li
                key={name}
                id={neededId(name)}
                tabIndex={-1}
                className={cn(
                  "flex items-start gap-2 rounded-control py-1 text-body text-text",
                  isWrong && "text-danger-text",
                )}
              >
                <Icon
                  className={cn(
                    "mt-0.5 size-5 shrink-0",
                    column === null ? "text-warning-text" : "text-success-text",
                    isWrong && "text-danger-text",
                  )}
                  aria-hidden="true"
                />
                <span className="min-w-0 break-words">
                  {fieldLabel(name)}:{" "}
                  {column === null ? (
                    "no column chosen. Choose it below, next to its column."
                  ) : (
                    <strong className="font-semibold">{column}</strong>
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      </section>

      <section aria-labelledby={`${formId}-columns`} className="space-y-4">
        <div>
          <h3 id={`${formId}-columns`} className="text-subheading text-text">
            Columns in your file
          </h3>
          <p className="text-small text-muted">
            Say what each column holds. Leave out the ones that Engage does not need.
          </p>
        </div>
        <div className="grid gap-x-6 gap-y-4 sm:grid-cols-2">
          {headers.map((header, index) => (
            <FormField
              key={header}
              id={selectId(index)}
              label={header}
              className="min-w-0 break-words"
              error={
                wasChecked && repeated.has(header) ? repeatedText(repeated.get(header)) : undefined
              }
            >
              {(a11y) => (
                <select
                  {...a11y}
                  value={mapping[header]}
                  onChange={(event) =>
                    setMapping((before) => ({ ...before, [header]: event.target.value }))
                  }
                  className={controlClassName}
                >
                  <option value="">Leave out</option>
                  <optgroup label="Needed">
                    {needed.map(({ name }) => (
                      <option key={name} value={name}>
                        {fieldLabel(name)}
                      </option>
                    ))}
                  </optgroup>
                  <optgroup label="Optional">
                    {optional.map(({ name }) => (
                      <option key={name} value={name}>
                        {fieldLabel(name)}
                      </option>
                    ))}
                  </optgroup>
                </select>
              )}
            </FormField>
          ))}
        </div>
      </section>

      <div className="flex flex-wrap gap-2 border-t border-border pt-4">
        <Button type="submit" isLoading={isSaving}>
          Check the rows
        </Button>
        {secondaryAction}
      </div>
    </form>
  );
};

/**
 * Says that two columns are set to one field.
 *
 * @param earlier - The other column.
 * @returns What to do about it.
 */
function repeatedText(earlier: string | undefined): string {
  return `The column "${earlier}" has this field too. Choose another field for one of them.`;
}
